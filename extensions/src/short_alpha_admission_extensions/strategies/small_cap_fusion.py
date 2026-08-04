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
from short_alpha_admission.schema import normalise_signals
from .gdhs_factors import gdhs_score


STRATEGY_VERSION = "v1"


# ── Rolling IC factor helpers (ported from rolling_ic_fusion.py) ──


def _pct_to_decimal(s: pd.Series) -> pd.Series:
    return s / 100.0


def _compute_f1_amount(panel: pd.DataFrame) -> pd.Series:
    """F1: 成交额倒序 = -amount_ma5 (low amount = liquidity premium)."""
    amt = panel.groupby("stock_code", group_keys=False)["amount_cny"].transform(
        lambda x: x.rolling(5, min_periods=2).mean(),
    )
    return (-amt).fillna(0.0)


def _compute_f2_mom20(panel: pd.DataFrame) -> pd.Series:
    """F2: 20日动量倒序 = -cumret_20 (reversal effect)."""
    ret = panel.groupby("stock_code", group_keys=False)["pct_change"].transform(_pct_to_decimal)
    cumret = ret.groupby(panel["stock_code"], group_keys=False).transform(
        lambda x: x.rolling(20, min_periods=5).apply(
            lambda y: np.prod(1 + y) - 1, raw=True,
        ),
    )
    return (-cumret).fillna(0.0)


def _compute_f3_lowvol_20(panel: pd.DataFrame) -> pd.Series:
    """F3: 20日低波动 = -ts_std(ret, 20)."""
    ret = panel.groupby("stock_code", group_keys=False)["pct_change"].transform(_pct_to_decimal)
    vol = ret.groupby(panel["stock_code"], group_keys=False).transform(
        lambda x: x.rolling(20, min_periods=5).std(),
    )
    return (-vol).fillna(0.0)


# ── Industry neutralization (Shenwan L2, demean) ──


def _cross_sectional_zscore(values: pd.Series, group: pd.Series) -> pd.Series:
    """Cross-sectional z-score per trade_date group."""
    return values.groupby(group, group_keys=False).transform(zscore)


def _industry_neutralize(
    panel: pd.DataFrame, value_col: str, industry_col: str = "industry_l2",
) -> pd.DataFrame:
    """Demean within-industry: z = z - industry_mean(z)."""
    grouped = panel.groupby([industry_col, "trade_date"], group_keys=False)[value_col]
    panel[f"{value_col}_neutral"] = grouped.transform(lambda x: x - x.mean())
    return panel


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
    codes = data_provider.universe(pool, as_of=end or start)
    request = DataRequest.build(start=start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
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
    panel = panel.merge(
        db[["stock_code", "trade_date", "circ_mv_cny", "turnover_rate_f_pct"]],
        on=["stock_code", "trade_date"], how="left", validate="one_to_one",
    )
    panel["turnover"] = pd.to_numeric(panel["turnover_rate_f_pct"], errors="coerce")
    g2 = panel.groupby("stock_code", group_keys=False)
    panel["lowTO_5d"] = -g2["turnover"].transform(lambda s: s.rolling(5, min_periods=3).mean())

    # Load GDHS data
    gdhs = data_provider.read("gdhs.daily", request)
    if not gdhs.empty:
        panel = panel.merge(
            gdhs[["stock_code", "trade_date", "gdhs_count_current",
                  "top10_herfindahl", "gdhs_change_pct"]],
            on=["stock_code", "trade_date"], how="left", validate="one_to_one",
        )
    else:
        panel["gdhs_count_current"] = np.nan
        panel["top10_herfindahl"] = np.nan
        panel["gdhs_change_pct"] = np.nan

    # ── Rolling IC factor computation ──

    # Add daily return (pct_change) needed by rolling IC factors
    g_pct = panel.groupby("stock_code", group_keys=False)["close"]
    panel["pct_change"] = g_pct.transform(lambda s: s.pct_change() * 100.0)
    panel["pct_change"] = panel["pct_change"].fillna(0.0)
    
    panel["f1_amount"] = _compute_f1_amount(panel)
    panel["f2_mom20"] = _compute_f2_mom20(panel)
    panel["f3_lowvol20"] = _compute_f3_lowvol_20(panel)

    # ── Industry neutralization (optional, Shenwan L2) ──
    ind = data_provider.read("industry_pit", request)
    if not ind.empty:
        ind_map = ind.drop_duplicates(subset=["stock_code", "trade_date"])
        panel = panel.merge(
            ind_map[["stock_code", "trade_date", "industry_l2"]],
            on=["stock_code", "trade_date"], how="left", validate="many_to_one",
        )
        panel["industry_l2"] = panel["industry_l2"].fillna("UNKNOWN")
    else:
        panel["industry_l2"] = "UNKNOWN"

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
    if panel["industry_l2"].notna().any() and panel["industry_l2"].nunique() > 1:
        for name in list(components):
            panel = _industry_neutralize(panel, name, "industry_l2")
            ncol = f'{name}_neutral'
            if ncol in panel.columns:
                neutralized = panel[ncol].notna()
                panel.loc[neutralized, name] = panel.loc[neutralized, ncol]

    # Equal-weight composite of all 7 factors
    panel["score"] = panel[list(components)].mean(axis=1)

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
    sources = ["stock_daily", "daily_basic", "gdhs.daily"]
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
