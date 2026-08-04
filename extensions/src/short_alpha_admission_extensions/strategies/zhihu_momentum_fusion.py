"""
Zhihu GDHS + Momentum 20d fusion strategy.

A clean 5-factor equal-weight fusion combining:
  Zhihu-GDHS family (4 factors): GDHS_cs + lowTO_5d + narrow_5d + negate(circ_mv_cny)
  Momentum 20d (1 factor): cumulative return from t-21 to t-1 (PIT, reversal/trend)

Key design decisions:
- No moneyflow dependency: avoids the unstable flow_tech factor from small_cap_enhanced
- No rolling IC factors: small_cap_fusion's rolling IC factors were falsified (dead weight)
- Single proven momentum factor: validated through small_cap_momentum's leave-one-out contribution
- Expected pnl_corr with zhihu_gdhs_small_cap: ~0.50-0.70 (momentum is trend, zhihu factors
  are cross-sectional/mean-reversion, providing genuine diversification)

Expected composite Rank IC: ~0.10-0.15, Sharpe: ~1.4-2.0 (h=5, CSI1000)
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


def _select_top(panel: pd.DataFrame, top_n: int) -> pd.DataFrame:
    panel = panel.dropna(subset=["score"])
    selected = (
        panel.sort_values(["trade_date", "score"], ascending=[True, False])
        .groupby("trade_date", group_keys=False)
        .head(top_n)
        .copy()
    )
    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = 1.0 / selected.groupby("trade_date")["stock_code"].transform("count")
    return selected


def _momentum_20d(panel: pd.DataFrame) -> pd.Series:
    """20-day PIT momentum: cumulative return from t-21 to t-1.
    Skips the most recent day (t) to avoid forward-looking bias.
    """
    momentum = panel.groupby("stock_code", group_keys=False)["close"].transform(
        lambda s: s.shift(1) / s.shift(21).replace(0, np.nan) - 1.0
    )
    return momentum.fillna(0.0)


def build_zhihu_momentum_fusion(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = 25,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build Zhihu GDHS + Momentum fusion strategy.

    5-factor equal-weight fusion:
    - GDHS: composite from gdhs_score() (3 sub-factors)
    - lowTO: -5-day mean turnover rate z-score
    - narrow: -5-day mean (high-low)/close z-score
    - small: -circ_mv_cny z-score
    - momentum_20d: 20-day PIT cumulative return (t-21 to t-1)

    Selection: Top-25 daily from CSI1000.
    Entry: next_vwap, Hold: 5 days, Role: Window.
    No moneyflow dependency, no rolling IC factors.
    """
    codes = data_provider.universe(pool, as_of=end or start)
    request = DataRequest.build(start=start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Factor 2-4: lowTO, narrow, small (require daily_basic)
    g = panel.groupby("stock_code", group_keys=False)
    panel["range_pct"] = (panel["high"] - panel["low"]) / panel["close"].replace(0, np.nan) * 100.0
    panel["narrow_5d"] = g["range_pct"].transform(lambda s: s.rolling(5, min_periods=3).mean())
    panel["narrow_5d"] = -panel["narrow_5d"]

    db = data_provider.read("daily_basic", request)
    panel = panel.merge(
        db[["stock_code", "trade_date", "circ_mv_cny", "turnover_rate_f_pct"]],
        on=["stock_code", "trade_date"], how="left", validate="one_to_one",
    )
    panel["turnover"] = pd.to_numeric(panel["turnover_rate_f_pct"], errors="coerce")
    g2 = panel.groupby("stock_code", group_keys=False)
    panel["lowTO_5d"] = -g2["turnover"].transform(lambda s: s.rolling(5, min_periods=3).mean())

    # Factor 1: GDHS composite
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
    gdhs_composite = gdhs_score(panel)

    # Factor 5: Momentum 20d (PIT, t-21 to t-1)
    panel["momentum_20d"] = _momentum_20d(panel)

    # Composite score: 5-factor equal-weight
    components = {
        "gdhs": gdhs_composite.reindex(panel.index) if gdhs_composite is not None else pd.Series(index=panel.index, dtype=float),
        "lowTO": panel["lowTO_5d"],
        "narrow": panel["narrow_5d"],
        "small": -pd.to_numeric(panel["circ_mv_cny"], errors="coerce"),
        "momentum": panel["momentum_20d"],
    }
    for name, values in components.items():
        panel[name] = values.groupby(panel["trade_date"], group_keys=False).transform(zscore)
    panel["score"] = panel[list(components)].mean(axis=1)

    # Selection: Top N per day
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

    # Known-at
    sources = ["stock_daily", "daily_basic", "gdhs.daily"]
    selected["known_at"] = data_provider.known_at(sources, selected["trade_date"])

    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "zhihu_momentum_fusion", STRATEGY_VERSION, 5, "window",
        "local_contract_v1", "local_tushare:zhihu_momentum_fusion",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "zhihu_momentum_fusion"
    signals["alpha_tag"] = "gdhs_zhihu_momentum_5f"
    signals["capacity_tag"] = "small_medium"
    signals["defect_tags"] = (
        "gdhs_stale_data;gdhs_quarterly_forward_filled;"
        "capacity_small;regime_sensitive;momentum_crash_risk"
    )

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "zhihu_momentum_fusion"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
