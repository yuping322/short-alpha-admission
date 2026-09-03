"""Small-cap multi-family fusion strategy.

7-factor equal-weight fusion combining:
  GDHS-Zhihu family (4 factors): GDHS + lowTO + narrow + small
  Rolling IC family (3 factors): F1_amount + F2_mom20_rev + F3_lowvol20

This fusion targets:
- Low inter-factor correlation: GDHS-zhihu family (quarterly signal) vs
  rolling IC family (daily price/volume signal) are expected ~0.05-0.15
- No moneyflow dependency (avoiding the flow_tech overfit seen in enhanced)
- Both families validated independently in the admission framework

Expected Rank IC: ~0.08-0.14, Sharpe: ~1.2-1.8 (h=5, CSI1000)
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.data import zscore
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals
from .gdhs_factors import gdhs_score
from .factor_utils import (
    attach_complete_industry,
    industry_neutralize,
    merge_required_features,
    rolling_amount_factor,
    rolling_low_volatility_factor,
    rolling_reversal_factor,
)


STRATEGY_VERSION = "v1"


# ── Fusion builder ──


def build_small_cap_fusion(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = 25,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the small-cap multi-family fusion strategy.

    7-factor equal-weight fusion with optional industry neutralization.
    Factors split across two signal families:

    GDHS-Zhihu (4 factors, ~quarterly signal):
    - gdhs: composite from gdhs_score()
    - lowTO: -5-day mean turnover rate z-score
    - narrow: -5-day mean (high-low)/close z-score
    - small: -circ_mv_cny z-score

    Rolling IC (3 factors, ~daily signal):
    - F1_amount: -amount_ma5 (low amount = liquidity premium)
    - F2_mom20: -cumret_20 (20-day reversal)
    - F3_lowvol20: -ts_std(ret, 20) (20-day low volatility)

    Parameters
    ----------
    root : Path
        Project root.
    start : str
        Start date (inclusive).
    end : str | None
        End date (inclusive).
    pool : str
        Universe pool (default "csi1000").
    top_n : int
        Selection size (default 25).
    data_provider : MarketDataProvider
        Local Tushare data provider.

    Returns
    -------
    signals : pd.DataFrame
        Normalised signal rows.
    daily : pd.DataFrame
        Per-date summary.
    """
    codes, universe_history = load_universe(data_provider, pool, start, end)
    request = DataRequest.build(start=start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    # ── GDHS-Zhihu factor computation ──

    # Price-derived features
    g = panel.groupby("stock_code", group_keys=False)
    panel["range_pct"] = (panel["high"] - panel["low"]) / panel["close"].replace(0, np.nan) * 100.0
    panel["narrow_5d"] = g["range_pct"].transform(lambda s: s.rolling(5, min_periods=3).mean())
    panel["narrow_5d"] = -panel["narrow_5d"]

    # Load daily_basic for circ_mv_cny and turnover_rate_f_pct
    db = data_provider.read("daily_basic", request)
    panel = merge_required_features(
        panel, db, ["circ_mv_cny", "turnover_rate_f_pct"], dataset_id="daily_basic",
    )
    panel["turnover"] = pd.to_numeric(panel["turnover_rate_f_pct"], errors="coerce")
    g2 = panel.groupby("stock_code", group_keys=False)
    panel["lowTO_5d"] = -g2["turnover"].transform(lambda s: s.rolling(5, min_periods=3).mean())

    # Load GDHS data
    gdhs = data_provider.read("gdhs.daily", request)
    panel = merge_required_features(
        panel, gdhs, ["gdhs_count_current", "top10_herfindahl", "gdhs_change_pct"],
        dataset_id="gdhs.daily", coverage="available",
    )

    # ── Rolling IC factor computation ──

    # Add daily return (pct_change) needed by rolling IC factors
    g_pct = panel.groupby("stock_code", group_keys=False)["close"]
    panel["pct_change"] = g_pct.transform(lambda s: s.pct_change() * 100.0)
    panel["pct_change"] = panel["pct_change"].fillna(0.0)
    
    panel["f1_amount"] = rolling_amount_factor(panel)
    panel["f2_mom20"] = rolling_reversal_factor(panel)
    panel["f3_lowvol20"] = rolling_low_volatility_factor(panel)

    # ── Industry neutralization (required, Shenwan L2) ──
    ind = data_provider.read("industry_pit", request)
    panel = attach_complete_industry(panel, ind)

    # ── Composite score ──

    # GDHS composite via gdhs_score()
    gdhs_composite = gdhs_score(panel)

    components = {
        "gdhs": gdhs_composite.reindex(panel.index) if gdhs_composite is not None else pd.Series(index=panel.index, dtype=float),
        "lowTO": panel["lowTO_5d"],
        "narrow": panel["narrow_5d"],
        "small": -pd.to_numeric(panel["circ_mv_cny"], errors="coerce"),
        "f1_amount": panel["f1_amount"],
        "f2_mom20": panel["f2_mom20"],
        "f3_lowvol20": panel["f3_lowvol20"],
    }

    # Z-score each component daily
    for name, values in components.items():
        panel[name] = values.groupby(panel["trade_date"], group_keys=False).transform(zscore)

    # Industry neutralization: demean within-industry after z-scoring
    for name in list(components):
        panel = industry_neutralize(panel, name, "industry_l2")
        panel[name] = panel[f"{name}_neutral"]

    # Equal-weight composite of all 7 factors
    panel["score"] = panel[list(components)].mean(axis=1, skipna=False)

    # ── Selection: Top N per day ──
    panel = panel.dropna(subset=["score"])
    selected = (
        panel.sort_values(["trade_date", "score"], ascending=[True, False])
        .groupby("trade_date", group_keys=False)
        .head(top_n)
        .copy()
    )
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = 1.0 / selected.groupby("trade_date")["stock_code"].transform("count")

    # ── Known-at ──
    sources = ["stock_daily", "daily_basic", "gdhs.daily", "industry_pit"]
    selected["known_at"] = data_provider.known_at(sources, selected["trade_date"])

    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "small_cap_fusion", STRATEGY_VERSION, 5, "window",
        "local_contract_v1", "local_tushare:small_cap_fusion",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "small_cap_fusion"
    signals["alpha_tag"] = "gdhs_zhihu_rolling_ic_7f"
    signals["capacity_tag"] = "small_medium"
    signals["defect_tags"] = (
        "gdhs_stale_data;gdhs_quarterly_forward_filled;"
        "capacity_small;regime_sensitive;ic_attenuation;"
        "no_moneyflow_dependency_but_gdhs"
    )

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "small_cap_fusion"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
