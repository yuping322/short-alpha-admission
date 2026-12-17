"""CSI300 4-Pillar Orthogonal True-Alpha Rank-Buffered Strategy.

Combines four verified Tier-1 orthogonal daily-frequency Alpha pillars from
the ``analysis_v2`` full-universe factor audit (all strictly causal, zero
quarterly-fundamental lag):

1. ``-liquidity_liq_beta_120``: Low 120d liquidity beta vs. cross-sectional
   aggregate volume growth (defensive liquidity-shock resilience).
2. ``prod_amt_std``: ``-ts_std(amount_cny, 10)`` (low 10d turnover-amount
   volatility; quiet institutional flow).
3. ``-skewness_120``: Low 120d daily return skewness (avoids lottery-like
   right-tail drag).
4. ``talib_CORREL_20``: High 20d Pearson correlation between daily ``high``
   and ``low`` (coherent intraday range structure).

Uses a strictly causal Top-20 / Exit-50 rank continuation buffer refreshed on
monthly first-trading-day checkpoints and emitted on every active trading day
(matching SAA ``structure_repair_buf_v1`` live-book tranche semantics so
``hold_days=20`` window tranches maintain full capital usage with netted
rebalance).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.market_data.provider import MarketDataProvider

from .jq_complement_common import (
    apply_pool,
    emit_signals,
    load_price_panel,
    mark_tradable_flags,
    rebalance_dates,
    signal_window,
    universe_codes,
)

STRATEGY_ID = "csi300_ortho4_alpha_buf_v1"
STRATEGY_VERSION = "v1"
FAMILY = "csi300_ortho4_alpha"
HOLD_DAYS = 20
TOP_N = 20
EXIT_RANK = 50
MIN_NAMES = 5
LIQ_BETA_WINDOW = 120
LIQ_BETA_MIN_PERIODS = 30
AMT_STD_WINDOW = 10
SKEW_WINDOW = 120
SKEW_MIN_PERIODS = 40
CORREL_WINDOW = 20
CORREL_MIN_PERIODS = 15
MIN_PILLARS = 3


def _wide(panel: pd.DataFrame, column: str) -> pd.DataFrame:
    return (
        panel.pivot_table(
            index="trade_date",
            columns="stock_code",
            values=column,
            aggfunc="last",
        )
        .sort_index()
        .apply(pd.to_numeric, errors="coerce")
    )


def compute_ortho4_factor_panels(
    panel: pd.DataFrame,
    *,
    liq_beta_window: int = LIQ_BETA_WINDOW,
    liq_beta_min_periods: int = LIQ_BETA_MIN_PERIODS,
    amt_std_window: int = AMT_STD_WINDOW,
    skew_window: int = SKEW_WINDOW,
    skew_min_periods: int = SKEW_MIN_PERIODS,
    correl_window: int = CORREL_WINDOW,
    correl_min_periods: int = CORREL_MIN_PERIODS,
) -> dict[str, pd.DataFrame]:
    """Compute the 4 strictly causal directional factor panels (higher = better)."""
    close = _wide(panel, "close")
    high = _wide(panel, "high")
    low = _wide(panel, "low")
    volume = _wide(panel, "volume")
    amount = _wide(panel, "amount_cny")

    if "adj_factor" in panel.columns:
        adj = _wide(panel, "adj_factor").reindex_like(close)
        price_for_ret = close * adj.where(adj.notna() & (adj > 0), 1.0)
    else:
        price_for_ret = close

    # 1. -liquidity_liq_beta_120 (lower liquidity beta is better)
    market_vol = volume.sum(axis=1, min_count=1).replace(0, np.nan)
    market_vol_pct = market_vol.pct_change(fill_method=None)
    if "turnover_rate_f_pct" in panel.columns and panel["turnover_rate_f_pct"].notna().any():
        liq_base = _wide(panel, "turnover_rate_f_pct").reindex_like(volume)
        liq_base = liq_base.where(liq_base.notna() & (liq_base > 0), volume)
    else:
        liq_base = volume
    liq_chg = liq_base.replace(0, np.nan).pct_change(fill_method=None)
    cov_liq = liq_chg.rolling(liq_beta_window, min_periods=liq_beta_min_periods).cov(market_vol_pct)
    var_mkt = market_vol_pct.rolling(liq_beta_window, min_periods=liq_beta_min_periods).var()
    liq_beta = cov_liq.div(var_mkt.replace(0, np.nan), axis=0).replace([np.inf, -np.inf], np.nan)
    p1_neg_liq_beta = -liq_beta

    # 2. prod_amt_std = -ts_std(amount_cny, 10) (quieter amount volatility is better)
    p2_prod_amt_std = -amount.rolling(amt_std_window, min_periods=amt_std_window).std()

    # 3. -skewness_120 (lower return skewness avoids right-tail lottery drag)
    ret_1d = price_for_ret.replace(0, np.nan).pct_change(fill_method=None)
    p3_neg_skew = -ret_1d.rolling(skew_window, min_periods=skew_min_periods).skew()

    # 4. talib_CORREL_20 = rolling_corr(high, low, 20) (coherent intraday range)
    p4_correl = (
        high.rolling(correl_window, min_periods=correl_min_periods)
        .corr(low)
        .replace([np.inf, -np.inf], np.nan)
    )

    return {
        "neg_liq_beta_120": p1_neg_liq_beta,
        "prod_amt_std": p2_prod_amt_std,
        "neg_skewness_120": p3_neg_skew,
        "talib_correl_20": p4_correl,
    }


def _select_with_rank_buffer(
    scores: pd.Series,
    held: set[str],
    *,
    top_n: int,
    exit_rank: int,
    min_names: int,
) -> tuple[list[str], pd.Series]:
    """Strictly causal Top-N / Exit-K rank continuation buffer."""
    clean = scores.dropna()
    if len(clean) < min_names:
        return [], pd.Series(dtype=float)
    ranked_df = (
        clean.rename("score")
        .reset_index()
        .rename(columns={clean.index.name or "index": "stock_code"})
        .sort_values(["score", "stock_code"], ascending=[False, True])
        .reset_index(drop=True)
    )
    ranked_df["rank"] = np.arange(1, len(ranked_df) + 1)
    effective_exit = max(int(exit_rank), int(top_n))

    kept = ranked_df.loc[
        ranked_df["stock_code"].isin(held) & (ranked_df["rank"] <= effective_exit),
        "stock_code",
    ].tolist()[:top_n]
    kept_set = set(kept)

    slots_left = max(0, int(top_n) - len(kept))
    additions = ranked_df.loc[
        ~ranked_df["stock_code"].isin(kept_set),
        "stock_code",
    ].tolist()[:slots_left]

    chosen_codes = kept + additions
    chosen_scores = clean.reindex(chosen_codes)
    return chosen_codes, chosen_scores


def build_csi300_ortho4_alpha_buf(
    root: Path,
    start: str,
    end: str | None = None,
    *,
    data_provider: MarketDataProvider,
    top_n: int = TOP_N,
    exit_rank: int = EXIT_RANK,
    hold_days: int = HOLD_DAYS,
    min_names: int = MIN_NAMES,
    pool: str = "csi300",
    rebalance: str = "monthly",
    emit_daily: bool = True,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build SAA-compliant signals and observations for ``csi300_ortho4_alpha_buf_v1``."""
    del root, kwargs
    codes, history = universe_codes(data_provider, pool, start, end)
    panel, _request = load_price_panel(
        data_provider,
        start,
        end,
        stock_codes=codes or None,
        lookback_days=260,
        require_basics=False,
    )
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    if pool:
        panel = apply_pool(panel, history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    required = {"stock_code", "trade_date", "high", "low", "close", "volume", "amount_cny"}
    missing = required.difference(panel.columns)
    if missing:
        raise ValueError(f"stock_daily columns {sorted(missing)} are required")

    # Drop non-trading / holiday placeholder rows before rolling factor calculations.
    active_mask = (
        (pd.to_numeric(panel["close"], errors="coerce") > 0)
        & (pd.to_numeric(panel["volume"], errors="coerce") > 0)
        & (pd.to_numeric(panel["amount_cny"], errors="coerce") > 0)
    )
    panel = panel.loc[active_mask].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    panel = mark_tradable_flags(panel, data_provider)
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)

    factor_panels = compute_ortho4_factor_panels(panel)

    window = signal_window(panel, start)
    if window.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Determine valid active trading sessions (>= min_names tradable stocks).
    tradable_win = window.loc[~window["is_st"].fillna(False)].copy()
    day_counts = tradable_win.groupby("trade_date")["stock_code"].nunique()
    valid_days = sorted(day_counts.loc[day_counts >= min_names].index.tolist())
    if not valid_days:
        return pd.DataFrame(), pd.DataFrame()

    valid_day_series = pd.Series(valid_days)
    rebal_mask = rebalance_dates(valid_day_series, rebalance)
    rebal_set = set(valid_day_series.loc[rebal_mask.to_numpy()].tolist())

    held: set[str] = set()
    active_roster: list[str] = []
    active_scores: pd.Series = pd.Series(dtype=float)
    chosen_frames: list[pd.DataFrame] = []

    by_day = {d: grp for d, grp in tradable_win.groupby("trade_date", sort=True)}

    for day in valid_days:
        day_df = by_day.get(day)
        if day_df is None or len(day_df) < min_names:
            continue

        should_refresh = (day in rebal_set) or (not active_roster)
        if should_refresh:
            day_codes = day_df["stock_code"].drop_duplicates().tolist()
            rank_cols: list[pd.Series] = []
            for fname, fpanel in factor_panels.items():
                if day not in fpanel.index:
                    continue
                vals = fpanel.loc[day].reindex(day_codes)
                if int(vals.notna().sum()) < min_names:
                    continue
                rank_cols.append(vals.rank(pct=True, method="average").rename(fname))

            if len(rank_cols) >= MIN_PILLARS:
                rank_df = pd.concat(rank_cols, axis=1)
                valid_pillars = rank_df.notna().sum(axis=1)
                composite = rank_df.mean(axis=1).where(valid_pillars >= MIN_PILLARS)
                chosen_codes, chosen_scores = _select_with_rank_buffer(
                    composite,
                    held,
                    top_n=top_n,
                    exit_rank=exit_rank,
                    min_names=min_names,
                )
                if chosen_codes:
                    held = set(chosen_codes)
                    active_roster = chosen_codes
                    active_scores = chosen_scores

        if not active_roster:
            continue
        if not emit_daily and not should_refresh:
            continue

        day_sel = (
            day_df.loc[day_df["stock_code"].isin(active_roster)]
            .drop_duplicates("stock_code")
            .copy()
        )
        if day_sel.empty:
            continue
        day_sel["signal_score"] = day_sel["stock_code"].map(active_scores).fillna(0.5).astype(float)
        day_sel["raw_weight"] = 1.0 / float(len(day_sel))
        chosen_frames.append(day_sel)

    selected = pd.concat(chosen_frames, ignore_index=True) if chosen_frames else pd.DataFrame()
    return emit_signals(
        selected,
        strategy_id=STRATEGY_ID,
        version=STRATEGY_VERSION,
        hold_days=hold_days,
        signal_type="window",
        source_artifact=STRATEGY_ID,
        defect_tags="static_st",
        beta_tag=pool,
        alpha_tag="ortho4_liqbeta_amtstd_skew_correl",
        provider=data_provider,
        datasets=["stock_daily", "universe_csi300_pit", "stock_basic"],
    )
