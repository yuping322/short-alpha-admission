"""GDHS + Quality fusion strategy.

Combines GDHS (shareholder concentration) factors with quality
(fundamental) factors to create a 6-factor equal-weight small-cap strategy.

GDHS factors (3): cross-sectional GDHS, Herfindahl concentration, change momentum
Quality factors (3): ROE_waa, netprofit_yoy, ocf_to_profit

Research rationale:
- GDHS provides non-price informational edge (quarterly shareholder data)
- Quality provides fundamental validation that concentration is driven by
  genuine earnings improvement rather than price manipulation
- The two families have expected low correlation (~0.05-0.20)
- No moneyflow dependency — different signal cycle from small_cap_enhanced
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
from .quality_factors import merge_quality_into_panel, quality_score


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


def build_gdhs_quality_fusion(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = 25,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build GDHS + Quality fusion strategy.

    6-factor equal-weight composite:
    - GDHS cross-sectional + Herfindahl + change momentum (3 factors)
    - ROE_waa + netprofit_yoy + ocf_to_profit (3 quality factors)

    Selection: Top-25 daily from CSI1000.
    Entry: next_vwap, Hold: 5 days, Role: Window.
    """
    codes = data_provider.universe(pool, as_of=end or start)
    request = DataRequest.build(start=start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Price-derived features (needed for GDHS scoring context)
    g = panel.groupby("stock_code", group_keys=False)
    panel["range_pct"] = (panel["high"] - panel["low"]) / panel["close"].replace(0, np.nan) * 100.0
    panel["narrow_5d"] = g["range_pct"].transform(lambda s: s.rolling(5, min_periods=3).mean())

    # Load daily_basic for circ_mv_cny (used as universe context / exclusion gate)
    db = data_provider.read("daily_basic", request)
    panel = panel.merge(
        db[["stock_code", "trade_date", "circ_mv_cny", "turnover_rate_f_pct"]],
        on=["stock_code", "trade_date"], how="left", validate="one_to_one",
    )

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

    # Merge forward-filled financial indicators via quality_factors module
    panel = merge_quality_into_panel(panel, data_provider, request)

    # GDHS composite (3 sub-factors)
    gdhs_composite = gdhs_score(panel)

    # Quality composite (3 sub-factors)
    quality_comp = quality_score(panel)

    # 2-factor fusion: GDHS composite + quality composite (equal weight)
    # Both are already z-scored composites of their sub-factors
    components = {
        "gdhs_fusion": gdhs_composite.reindex(panel.index) if gdhs_composite is not None else pd.Series(0.0, index=panel.index),
        "quality": quality_comp.reindex(panel.index) if quality_comp is not None else pd.Series(0.0, index=panel.index),
    }
    panel = _zscore_components(panel, components)
    selected = _select_top(panel, top_n)

    # Known-at
    sources = ["stock_daily", "daily_basic", "gdhs.daily", "fina_indicator"]
    selected["known_at"] = data_provider.known_at(sources, selected["trade_date"])

    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "gdhs_quality_fusion", STRATEGY_VERSION, 5, "window",
        "local_contract_v1", "local_tushare:gdhs_quality_fusion",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "gdhs_quality_fusion"
    signals["alpha_tag"] = "gdhs_quality"
    signals["capacity_tag"] = "small_medium"
    signals["defect_tags"] = (
        "gdhs_stale_data;gdhs_quarterly_forward_filled;"
        "fina_indicator_stale;fina_indicator_quarterly_forward_filled;"
        "capacity_small;regime_sensitive;no_moneyflow_dependency"
    )

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "gdhs_quality_fusion"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily


def _zscore_components(panel: pd.DataFrame, components: dict[str, pd.Series]) -> pd.DataFrame:
    for name, values in components.items():
        panel[name] = values.groupby(panel.trade_date, group_keys=False).transform(zscore)
    panel["score"] = panel[list(components)].mean(axis=1)
    return panel
