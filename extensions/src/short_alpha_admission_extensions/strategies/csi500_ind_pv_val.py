"""CSI 500 Industry-Neutral Low-Turnover Price-Volume + Value strategy (v1).

Promoted from ``docs/archive/research/LARGE_MID_LOW_TURNOVER_ALPHA_20261208.md``
(commit ``53634d6``) after resolving the single turnover blocker identified
in that study: removing the forced 40-day liquidation rule and allowing
rank-buffered continuation (``exit_mult = 2.5``) on 20-session reviews.

=== Strict PIT Verification Summary (2024-03-01 .. 2026-12-04) ===
  - Strict PIT CSI500 constituents (``csi500_pit.parquet``), PIT ST,
    100-share lots, T+1 VWAP execution, SW2021 industry-neutral scoring.
  - Pure rank-buffered 20d (``exit_mult=2.5``, no forced 40d exit):
      20bp/side Net +30.89% (Sharpe +0.60, MDD -18.6%, ex-CSI500 +10.91pp,
      ex-CSI1000 +17.32pp, 2026 bear -3.4%), 40bp/side Stress +28.66%
      (ex-CSI500 +8.68pp), annualized one-way turnover ONLY 1.58x!
  - With 25% per-rebalance turnover cap:
      20bp/side Net +38.75% (Sharpe +0.72, MDD -18.7%, ex-CSI500 +18.77pp,
      ex-CSI1000 +25.18pp), 40bp/side Stress +36.73% (Sharpe +0.69),
      annualized one-way turnover 1.49x, max residual corr vs 10 active
      engines = +0.59.

=== Frozen Factor Formula (same as 53634d6, within-industry standardized) ===
  1. ``ret60_skip5``: 60-session momentum skipping the most recent 5 sessions.
  2. ``calm_volume``: ``-log(amt5_med / amt20_med)`` (volume contraction).
  3. ``earnings_yield``: ``1 / pe_ttm`` (positive PE only).
  4. ``book_yield``: ``1 / pb`` (positive PB only).

Within each trade date and SW2021 industry (``>= 3`` scorable stocks):
  - 2%/98% winsorize + z-score each factor, equal-weight average score.
  - Each industry budget = ``min(sector_count / index_count, 0.15)``.
  - Pick top ``ceil(0.20 * sector_count)`` names per industry, using
    rank-buffered continuation (``exit_mult = 2.5``) on cyclical 20-day
    rebalance dates (no forced 40-day exit).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .low_turnover_core import _merge_pit_industry
from .small_cap_universe import apply_universe_history, load_universe


STRATEGY_ID = "csi500_ind_pv_val_20d_v1"
STRATEGY_VERSION = "v1"
DEFAULT_HOLD_DAYS = 20
DEFAULT_EXIT_MULT = 2.5
DEFAULT_SECTOR_TOP_FRAC = 0.20
DEFAULT_MAX_SECTOR_BUDGET = 0.15
DEFAULT_MIN_AMT20_MED = 20_000_000.0
_WARMUP_CALENDAR_DAYS = 160


def _standardized(values: pd.Series) -> pd.Series:
    clipped = values.clip(values.quantile(0.02), values.quantile(0.98))
    scale = clipped.std(ddof=0)
    return (clipped - clipped.mean()) / scale if (pd.notna(scale) and scale > 0) else clipped * 0.0


def _score_csi500_day(pool_day: pd.DataFrame) -> pd.DataFrame:
    data = pool_day.loc[
        pool_day["amt20_med"].ge(DEFAULT_MIN_AMT20_MED)
        & pool_day["industry_tag"].notna()
        & pool_day["industry_tag"].ne("UNCLASSIFIED")
    ].copy()
    if data.empty:
        return data
    pe = pd.to_numeric(data["pe_ttm"], errors="coerce")
    pb = pd.to_numeric(data["pb"], errors="coerce")
    data["earnings_yield"] = np.where(pe > 0, 1.0 / pe, np.nan)
    data["book_yield"] = np.where(pb > 0, 1.0 / pb, np.nan)
    amt_ratio = data["amt5_med"] / data["amt20_med"].replace(0.0, np.nan)
    data["calm_volume"] = np.where(amt_ratio > 0, -np.log(amt_ratio), np.nan)
    factors = ["ret60_skip5", "calm_volume", "earnings_yield", "book_yield"]
    data = data.dropna(subset=factors)
    if data.empty:
        return data
    grouped = data.groupby("industry_tag", observed=True)
    data = data.loc[grouped["stock_code"].transform("size").ge(3)].copy()
    if data.empty:
        return data
    z = data.groupby("industry_tag", observed=True)[factors].transform(_standardized)
    data["score"] = z.mean(axis=1, skipna=False)
    return data.dropna(subset=["score"]).sort_values(["score", "stock_code"], ascending=[False, True])


def _select_industry_neutral_targets(
    scored: pd.DataFrame,
    index_rows: pd.DataFrame,
    held_codes: set[str],
    *,
    exit_mult: float = DEFAULT_EXIT_MULT,
    sector_top_frac: float = DEFAULT_SECTOR_TOP_FRAC,
    max_sector_budget: float = DEFAULT_MAX_SECTOR_BUDGET,
) -> pd.DataFrame:
    counts = index_rows["industry_tag"].value_counts()
    n_idx = max(int(len(index_rows)), 1)
    picked_rows: list[pd.DataFrame] = []
    for ind, group in scored.groupby("industry_tag", sort=True):
        sector_count = int(counts.get(ind, 0))
        if sector_count <= 0:
            continue
        count = int(np.ceil(sector_top_frac * sector_count))
        buf_lim = int(np.ceil(exit_mult * count))
        ranks = group["stock_code"].to_list()
        keep = [sym for sym in ranks[:buf_lim] if sym in held_codes][:count]
        kept = set(keep)
        picked = (keep + [sym for sym in ranks if sym not in kept])[:count]
        if not picked:
            continue
        budget = min(sector_count / float(n_idx), max_sector_budget)
        w = budget / float(len(picked))
        sub = group.loc[group["stock_code"].isin(picked)].copy()
        sub["target_weight"] = w
        picked_rows.append(sub)
    if not picked_rows:
        return pd.DataFrame()
    return pd.concat(picked_rows, ignore_index=True)


def build_csi500_ind_pv_val_20d(
    root: Path,
    start: str,
    end: str | None,
    *,
    pool: str = "csi500",
    hold_days: int = DEFAULT_HOLD_DAYS,
    exit_mult: float = DEFAULT_EXIT_MULT,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build strictly PIT CSI500 industry-neutral PV-Value low-turnover signals."""
    del root, kwargs
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=_WARMUP_CALENDAR_DAYS)).strftime("%Y-%m-%d")
    req = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    prices = data_provider.read("stock_daily", req)
    if prices is None or prices.empty:
        return pd.DataFrame(), pd.DataFrame()
    basic = data_provider.read("daily_basic", req)
    if basic is None or basic.empty:
        raise ValueError(f"daily_basic is required for {STRATEGY_ID}")

    panel = prices[[c for c in ("stock_code", "trade_date", "close", "high", "low", "amount_cny", "volume", "up_limit", "down_limit", "pct_change") if c in prices.columns]].copy()
    panel["trade_date"] = pd.to_datetime(panel["trade_date"], errors="coerce").astype("datetime64[ns]")
    basic = basic.copy()
    basic["trade_date"] = pd.to_datetime(basic["trade_date"], errors="coerce").astype("datetime64[ns]")
    keep_b = [c for c in ("stock_code", "trade_date", "pe_ttm", "pb") if c in basic.columns]
    basic = basic[keep_b].drop_duplicates(["stock_code", "trade_date"], keep="last")
    panel = panel.merge(basic, on=["stock_code", "trade_date"], how="left")

    # Compute rolling features per stock chronologically BEFORE PIT pool filtering
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    panel["close"] = pd.to_numeric(panel["close"], errors="coerce")
    panel["amount_cny"] = pd.to_numeric(panel["amount_cny"], errors="coerce")
    from .factor_utils import attach_adjusted_close

    panel = attach_adjusted_close(panel)
    g = panel.groupby("stock_code", group_keys=False)
    panel["ret60_skip5"] = g["adj_close"].shift(5) / g["adj_close"].shift(65) - 1.0
    panel["amt5_med"] = panel.groupby("stock_code")["amount_cny"].rolling(5, min_periods=5).median().reset_index(level=0, drop=True)
    panel["amt20_med"] = panel.groupby("stock_code")["amount_cny"].rolling(20, min_periods=20).median().reset_index(level=0, drop=True)

    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), prices

    eval_start = pd.Timestamp(start)
    panel = panel.loc[panel["trade_date"] >= eval_start].copy()
    if panel.empty:
        return pd.DataFrame(), prices

    panel = _merge_pit_industry(panel, data_provider, lookback_start, end)

    # Apply PIT ST exclusion cleanly
    from short_alpha_admission.market_data import DataContractError

    try:
        st_df = data_provider.read(
            "st_flags_pit",
            DataRequest.build(start=start, end=end, stock_codes=sorted(panel["stock_code"].unique())),
        )
    except (DataContractError, KeyError, NotImplementedError):
        st_df = None
    if st_df is not None and not st_df.empty and "is_st_pit" in st_df.columns:
        st_df = st_df[["stock_code", "trade_date", "is_st_pit"]].copy()
        st_df["trade_date"] = pd.to_datetime(st_df["trade_date"], errors="coerce").astype("datetime64[ns]")
        st_df = st_df.drop_duplicates(["stock_code", "trade_date"], keep="last")
        panel = panel.merge(st_df, on=["stock_code", "trade_date"], how="left")
        default_st = not st_df["is_st_pit"].fillna(False).astype(bool).all()
        panel = panel.loc[~panel["is_st_pit"].fillna(default_st).astype(bool)].copy()
    if panel.empty:
        return pd.DataFrame(), prices

    # Emit signals on every trade date with rank-buffered continuation anchored to
    # cyclical 20-session review checkpoints (no forced 40-day liquidation).
    all_dates = sorted(panel["trade_date"].unique())
    day_groups = {d: grp for d, grp in panel.groupby("trade_date", sort=False)}
    held_codes: set[str] = set()
    parts: list[pd.DataFrame] = []
    for idx, sig_date in enumerate(all_dates):
        index_rows = day_groups[sig_date]
        scored = _score_csi500_day(index_rows)
        if scored.empty:
            continue
        selected = _select_industry_neutral_targets(
            scored,
            index_rows,
            held_codes,
            exit_mult=float(exit_mult),
        )
        if selected.empty:
            continue
        if idx % int(hold_days) == 0:
            held_codes = set(selected["stock_code"].astype(str))
        selected = selected.copy()
        selected["signal_date"] = sig_date
        selected["hold_days"] = int(hold_days)
        parts.append(selected)

    if not parts:
        return pd.DataFrame(), prices

    out = pd.concat(parts, ignore_index=True)
    out["rank_pct"] = out.groupby("signal_date")["score"].rank(pct=True)
    known_fn = getattr(data_provider, "known_at", None)
    if callable(known_fn):
        out["known_at"] = known_fn(
            ["stock_daily", "daily_basic", "industry_pit", "universe_csi500_pit"],
            out["signal_date"],
        )
    signals = normalise_signals(
        out,
        STRATEGY_ID,
        STRATEGY_VERSION,
        int(hold_days),
        "window",
        "local_contract_v1",
        f"local_tushare:{STRATEGY_ID}",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "csi500_industry_neutral"
    signals["alpha_tag"] = "csi500_sw_pv_value_lowturn"
    signals["capacity_tag"] = "csi500_liquid_20m"
    signals["defect_tags"] = "long_only_midcap_equity_beta"
    daily = out.groupby("signal_date", as_index=False).agg(
        n_names=("stock_code", "nunique"),
        n_industries=("industry_tag", "nunique"),
        mean_score=("score", "mean"),
    ).rename(columns={"signal_date": "trade_date"})
    daily["strategy_id"] = STRATEGY_ID
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "local_contract_v1"
    return signals, daily
