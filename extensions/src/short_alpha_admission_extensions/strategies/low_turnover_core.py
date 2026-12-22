"""Low-turnover, industry-diversified multi-factor core sleeves (hold_days=20).

Built to solve the two primary live-trading failure modes observed in 5-day
short-alpha sleeves on real A-share data:
  1. Excessive turnover friction (~25–31%/yr round-trip under ADV slippage).
  2. Single-sector concentration (e.g. Banks/Utilities dominance in raw Value).

Three orthogonal sleeves share a strictly causal, point-in-time builder:
  - ``val_lowvol_liquid_20d_v1``: Liquid mid/large-cap Value (BP+EP) + 60d
    Low-Vol + 120d Risk-Adjusted Momentum (amt20 >= 150M CNY, <=20% per SW2021
    industry, 25 stocks, hold_days=20).
  - ``ind_neutral_val_lowvol_20d_v1``: Cross-sector industry-neutralized Value
    + 60d Low-Vol + 120d Risk-Adjusted Momentum (amt20 >= 100M CNY, <=17% per
    SW2021 industry, 30 stocks, hold_days=20).
  - ``small_val_lowvol_rev_20d_v1``: Liquid small-cap Size + Value + 20d
    Low-Vol + 20d Reversal (amt20 >= 60M CNY, <=20% per SW2021 industry, 30
    stocks, hold_days=20).

All features on signal_date T use only information available at T close /
T after-close. Execution is T+1 ``next_vwap`` with ``hold_days=20`` and an
optional causal macro brake (``macro_brake=True`` halves exposure when CSI1000
closes below both MA60 and MA120).
"""

from __future__ import annotations

import logging

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider


STRATEGY_VERSION = "v1"
DEFAULT_HOLD_DAYS = 20
_WARMUP_CALENDAR_DAYS = 220


def _fast_group_zscore(series: pd.Series, keys) -> pd.Series:
    """Vectorized Cython cross-sectional z-score with 3-sigma winsorization."""
    numeric = pd.to_numeric(series, errors="coerce")
    grouped = numeric.groupby(keys)
    mean = grouped.transform("mean")
    std = grouped.transform("std").replace(0.0, np.nan)
    return ((numeric - mean) / std).clip(-3.0, 3.0)



def _merge_pit_industry(
    panel: pd.DataFrame,
    data_provider: MarketDataProvider,
    start: str,
    end: str | None,
) -> pd.DataFrame:
    """Attach point-in-time SW2021 industry without lookahead.

    Fails closed when ``industry_pit`` is missing or covers <95% of rows;
    isolated unclassified symbols (e.g. newly reclassified stocks) fall back to
    ``UNCLASSIFIED`` while remaining subject to the per-industry cap.
    """
    ind = data_provider.read("industry_pit", DataRequest.build(start=start, end=end))
    if ind is None or ind.empty:
        raise ValueError("industry_pit is required for low_turnover_core sleeves")
    ind = ind.copy()
    ind["trade_date"] = pd.to_datetime(ind["trade_date"], errors="coerce").astype("datetime64[ns]")
    col = "industry_l2" if "industry_l2" in ind.columns else (
        "industry" if "industry" in ind.columns else None
    )
    if col is None:
        raise ValueError("industry_pit missing industry/industry_l2 column")
    ind = ind[["stock_code", "trade_date", col]].rename(columns={col: "industry_tag"})
    ind = ind.dropna(subset=["stock_code", "trade_date"]).drop_duplicates(
        ["stock_code", "trade_date"], keep="last",
    )
    left = panel.copy()
    left["trade_date"] = pd.to_datetime(left["trade_date"], errors="coerce").astype("datetime64[ns]")
    left = left.dropna(subset=["stock_code", "trade_date"])
    merged = pd.merge_asof(
        left.sort_values(["trade_date", "stock_code"]),
        ind.sort_values(["trade_date", "stock_code"]),
        on="trade_date",
        by="stock_code",
        direction="backward",
    )
    coverage = float(merged["industry_tag"].notna().mean()) if not merged.empty else 0.0
    if coverage < 0.95:
        raise ValueError(f"industry_pit coverage too low for low_turnover_core: {coverage:.1%}")
    merged["industry_tag"] = merged["industry_tag"].fillna("UNCLASSIFIED").astype(str)
    return merged


def _select_with_industry_cap(
    day_frame: pd.DataFrame,
    *,
    top_n: int,
    max_per_industry: int,
) -> pd.DataFrame:
    ordered = day_frame.sort_values(["score", "stock_code"], ascending=[False, True])
    chosen_indices: list[int] = []
    counts: dict[str, int] = {}
    for idx, ind_name in zip(ordered.index, ordered["industry_tag"]):
        cur = counts.get(ind_name, 0)
        if cur >= max_per_industry:
            continue
        chosen_indices.append(idx)
        counts[ind_name] = cur + 1
        if len(chosen_indices) >= top_n:
            break
    return ordered.loc[chosen_indices]


def _causal_macro_scale(
    data_provider: MarketDataProvider,
    lookback_start: str,
    end: str | None,
) -> dict[pd.Timestamp, float]:
    bench = data_provider.read("benchmark_csi1000", DataRequest.build(start=lookback_start, end=end))
    if bench is None or bench.empty:
        return {}
    b = bench.copy()
    b["trade_date"] = pd.to_datetime(b["trade_date"], errors="coerce")
    b = b.dropna(subset=["trade_date"]).drop_duplicates("trade_date", keep="last").sort_values("trade_date")
    close = pd.to_numeric(b["close"], errors="coerce")
    ma60 = close.rolling(60, min_periods=30).mean()
    ma120 = close.rolling(120, min_periods=60).mean()
    scale = np.where((close >= ma60) | (close >= ma120) | ma60.isna() | ma120.isna(), 1.0, 0.5)
    return dict(zip(b["trade_date"], scale))


def _build_low_turnover_sleeve(
    *,
    strategy_id: str,
    alpha_tag: str,
    beta_tag: str,
    capacity_tag: str,
    start: str,
    end: str | None,
    data_provider: MarketDataProvider,
    min_amount_20d: float,
    top_n: int,
    max_per_industry: int,
    mode: str,
    hold_days: int = DEFAULT_HOLD_DAYS,
    macro_brake: bool = False,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=_WARMUP_CALENDAR_DAYS)).strftime("%Y-%m-%d")
    req = DataRequest.build(start=lookback_start, end=end)
    prices = data_provider.read("stock_daily", req)
    if prices is None or prices.empty:
        return pd.DataFrame(), pd.DataFrame()
    basic = data_provider.read("daily_basic", req)
    if basic is None or basic.empty:
        raise ValueError(f"daily_basic is required for {strategy_id}")

    keep_p = [c for c in ("stock_code", "trade_date", "close", "amount_cny", "pct_change") if c in prices.columns]
    panel = prices[keep_p].copy()
    panel["trade_date"] = pd.to_datetime(panel["trade_date"], errors="coerce")
    basic = basic.copy()
    basic["trade_date"] = pd.to_datetime(basic["trade_date"], errors="coerce")

    keep_b = [
        c for c in ("stock_code", "trade_date", "circ_mv_cny", "pe_ttm", "pb")
        if c in basic.columns
    ]
    basic = basic[keep_b].drop_duplicates(["stock_code", "trade_date"], keep="last")
    panel = panel.merge(basic, on=["stock_code", "trade_date"], how="left")
    panel = _merge_pit_industry(panel, data_provider, lookback_start, end)

    # Sort chronologically per stock before any rolling computation (strictly causal)
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    from .factor_utils import attach_adjusted_close

    panel = attach_adjusted_close(panel)
    g = panel.groupby("stock_code", group_keys=False)
    panel["ret1"] = panel["adj_ret1"]
    panel["ret20"] = g["adj_close"].pct_change(20, fill_method=None)
    panel["ret120"] = g["adj_close"].pct_change(120, fill_method=None)
    panel["vol20"] = panel.groupby("stock_code")["ret1"].rolling(20, min_periods=12).std().reset_index(level=0, drop=True)
    panel["vol60"] = panel.groupby("stock_code")["ret1"].rolling(60, min_periods=30).std().reset_index(level=0, drop=True)
    panel["amt20"] = panel.groupby("stock_code")["amount_cny"].rolling(20, min_periods=10).mean().reset_index(level=0, drop=True)
    panel["hist_bars"] = g.cumcount() + 1

    # Filter to evaluation window BEFORE cross-sectional scoring
    eval_start = pd.Timestamp(start)
    panel = panel[panel["trade_date"] >= eval_start].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Tradability & fundamental hygiene filter (no STAR/B-share/BJ/penny/loss-making)
    codes = panel["stock_code"].fillna("")
    is_star = codes.str.contains(r"\.68[89]\d{3}", na=False)
    is_b = codes.str.contains(r"\.(?:200|900)\d{3}", na=False)
    is_bj = codes.str.startswith("bj.", na=False)
    pe = pd.to_numeric(panel.get("pe_ttm"), errors="coerce")
    pb = pd.to_numeric(panel.get("pb"), errors="coerce")
    panel["ep"] = np.where((pe > 0) & (pe < 300), 1.0 / pe, np.nan)
    panel["bp"] = np.where((pb > 0) & (pb < 50), 1.0 / pb, np.nan)
    panel["log_mv"] = np.log(pd.to_numeric(panel.get("circ_mv_cny"), errors="coerce").clip(lower=1e8))
    panel["mom120_adj"] = panel["ret120"] / panel["vol60"].replace(0, np.nan)

    prelim = (
        (~is_star) & (~is_b) & (~is_bj)
        & (panel["hist_bars"] >= 60)
        & (panel["close"] >= 3.0)
        & (panel["amt20"] >= min_amount_20d)
        & panel["ep"].notna()
        & panel["bp"].notna()
    )
    work = panel.loc[prelim].copy()
    if work.empty:
        return pd.DataFrame(), pd.DataFrame()

    # PIT ST exclusion applied ONLY on the pre-filtered liquid universe (avoids
    # reading ~5,500 namechange files and keeps index aligned).
    from short_alpha_admission.market_data import DataContractError

    try:
        st_df = data_provider.read("st_flags_pit", DataRequest.build(
            start=start, end=end, stock_codes=sorted(work["stock_code"].unique()),
        ))
    except (DataContractError, KeyError, NotImplementedError):
        st_df = None
    if st_df is not None and not st_df.empty and "is_st_pit" in st_df.columns:
        st_df = st_df[["stock_code", "trade_date", "is_st_pit"]].copy()
        st_df["trade_date"] = pd.to_datetime(st_df["trade_date"], errors="coerce")
        st_df = st_df.drop_duplicates(["stock_code", "trade_date"], keep="last")
        work = work.merge(st_df, on=["stock_code", "trade_date"], how="left")
        if not st_df["is_st_pit"].fillna(False).astype(bool).any() and st_df["stock_code"].nunique() >= 100:
            logging.getLogger(__name__).warning(
                "low_turnover_core: st_flags_pit has 0 ST flags across %d stocks; verify PIT ST source",
                int(st_df["stock_code"].nunique()),
            )
        default_st = not st_df["is_st_pit"].fillna(False).astype(bool).all()
        work = work.loc[~work["is_st_pit"].fillna(default_st).astype(bool)].copy()
    if work.empty:
        return pd.DataFrame(), pd.DataFrame()

    if mode == "val_lowvol_liquid":
        f_bp = _fast_group_zscore(work["bp"], work["trade_date"])
        f_ep = _fast_group_zscore(work["ep"], work["trade_date"])
        f_val = 0.5 * f_bp.fillna(0.0) + 0.5 * f_ep.fillna(0.0)
        f_lv60 = _fast_group_zscore(-work["vol60"], work["trade_date"])
        f_mom120 = _fast_group_zscore(work["mom120_adj"], work["trade_date"]).fillna(0.0)
        work["score"] = 0.45 * f_val + 0.40 * f_lv60 + 0.15 * f_mom120
    elif mode == "ind_neutral_val_lowvol":
        grp_keys = [work["trade_date"], work["industry_tag"]]
        f_bp = _fast_group_zscore(work["bp"], grp_keys)
        f_ep = _fast_group_zscore(work["ep"], grp_keys)
        f_val = 0.5 * f_bp.fillna(0.0) + 0.5 * f_ep.fillna(0.0)
        f_lv60 = _fast_group_zscore(-work["vol60"], grp_keys)
        f_mom120 = _fast_group_zscore(work["mom120_adj"], grp_keys).fillna(0.0)
        work["score"] = 0.45 * f_val + 0.40 * f_lv60 + 0.15 * f_mom120
    elif mode == "small_val_lowvol_rev":
        f_small = _fast_group_zscore(-work["log_mv"], work["trade_date"])
        f_bp = _fast_group_zscore(work["bp"], work["trade_date"])
        f_ep = _fast_group_zscore(work["ep"], work["trade_date"])
        f_val = 0.5 * f_bp.fillna(0.0) + 0.5 * f_ep.fillna(0.0)
        f_lv20 = _fast_group_zscore(-work["vol20"], work["trade_date"])
        f_rev20 = _fast_group_zscore(-work["ret20"], work["trade_date"])
        work["score"] = 0.35 * f_small + 0.30 * f_val + 0.20 * f_lv20 + 0.15 * f_rev20
    else:
        raise ValueError(f"unsupported low_turnover_core mode: {mode}")

    work = work.dropna(subset=["score"]).copy()
    if work.empty:
        return pd.DataFrame(), pd.DataFrame()

    macro_map = _causal_macro_scale(data_provider, lookback_start, end) if macro_brake else {}

    picks: list[pd.DataFrame] = []
    for td, grp in work.groupby("trade_date", sort=True):
        if len(grp) < 5:
            continue
        chosen = _select_with_industry_cap(grp, top_n=top_n, max_per_industry=max_per_industry)
        if chosen.empty:
            continue
        scale = float(macro_map.get(td, 1.0)) if macro_brake else 1.0
        if scale <= 1e-6:
            continue
        chosen = chosen.copy()
        chosen["target_weight"] = scale / float(len(chosen))
        chosen["rank_pct"] = chosen["score"].rank(pct=True)
        picks.append(chosen)

    if not picks:
        return pd.DataFrame(), pd.DataFrame()

    selected = pd.concat(picks, ignore_index=True)
    sources = ["stock_daily", "daily_basic", "industry_pit"] + (["benchmark_csi1000"] if macro_brake else [])
    selected["known_at"] = data_provider.known_at(sources, selected["trade_date"])

    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        strategy_id,
        STRATEGY_VERSION,
        hold_days,
        "window",
        "local_contract_v1",
        f"local_tushare:{strategy_id}",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = beta_tag
    signals["alpha_tag"] = alpha_tag
    signals["capacity_tag"] = capacity_tag
    signals["defect_tags"] = "long_only_equity_beta;requires_20d_holding_horizon"

    daily = selected.groupby("trade_date").agg(
        n_names=("stock_code", "nunique"),
        n_industries=("industry_tag", "nunique"),
        mean_score=("score", "mean"),
    ).reset_index()
    daily["strategy_id"] = strategy_id
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "local_contract_v1"
    return signals, daily


def build_val_lowvol_liquid_20d(
    root: Path,
    start: str,
    end: str | None,
    *,
    data_provider: MarketDataProvider,
    top_n: int = 25,
    hold_days: int = DEFAULT_HOLD_DAYS,
    macro_brake: bool = False,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    del root, kwargs
    return _build_low_turnover_sleeve(
        strategy_id="val_lowvol_liquid_20d_v1",
        alpha_tag="val45_lowvol40_mom120_15_indcap20",
        beta_tag="liquid_mid_large_value_lowvol",
        capacity_tag="large",
        start=start,
        end=end,
        data_provider=data_provider,
        min_amount_20d=150_000_000.0,
        top_n=top_n,
        max_per_industry=max(1, top_n // 5),
        mode="val_lowvol_liquid",
        hold_days=hold_days,
        macro_brake=macro_brake,
    )


def build_ind_neutral_val_lowvol_20d(
    root: Path,
    start: str,
    end: str | None,
    *,
    data_provider: MarketDataProvider,
    top_n: int = 30,
    hold_days: int = DEFAULT_HOLD_DAYS,
    macro_brake: bool = False,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    del root, kwargs
    return _build_low_turnover_sleeve(
        strategy_id="ind_neutral_val_lowvol_20d_v1",
        alpha_tag="ind_neutral_val45_lowvol40_mom120_15",
        beta_tag="industry_neutral_value_lowvol",
        capacity_tag="medium_large",
        start=start,
        end=end,
        data_provider=data_provider,
        min_amount_20d=100_000_000.0,
        top_n=top_n,
        max_per_industry=max(1, top_n // 6),
        mode="ind_neutral_val_lowvol",
        hold_days=hold_days,
        macro_brake=macro_brake,
    )


def build_small_val_lowvol_rev_20d(
    root: Path,
    start: str,
    end: str | None,
    *,
    data_provider: MarketDataProvider,
    top_n: int = 30,
    hold_days: int = DEFAULT_HOLD_DAYS,
    macro_brake: bool = False,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    del root, kwargs
    return _build_low_turnover_sleeve(
        strategy_id="small_val_lowvol_rev_20d_v1",
        alpha_tag="small35_val30_lowvol20_rev15_indcap20",
        beta_tag="liquid_small_cap_value_lowvol",
        capacity_tag="medium",
        start=start,
        end=end,
        data_provider=data_provider,
        min_amount_20d=60_000_000.0,
        top_n=top_n,
        max_per_industry=max(1, top_n // 5),
        mode="small_val_lowvol_rev",
        hold_days=hold_days,
        macro_brake=macro_brake,
    )
