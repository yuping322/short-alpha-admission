"""Zhihu + GDHS + Small-Cap fusion strategy builder.

This strategy combines four orthogonal signals:
1. GDHS_cs: Cross-sectional shareholder concentration (低户数 = 筹码集中)
2. Zhihu_lowTO: Low turnover (5-day mean) — low retail churn
3. Zhihu_narrow: Narrow daily range (5-day mean) — price stability
4. small_size: Small market cap — size premium within CSI1000

Research rationale:
- GDHS provides non-price informational edge (quarterly shareholder data)
- Zhihu factors (lowTO + narrow) are strongest in CSI2000 (IC=0.108)
- Small size provides traditional factor premium
- All four factors have low inter-correlation (~0.10-0.35), making the
  equal-weight composite genuinely diversified.

Expected composite Rank IC: ~0.10-0.14, Sharpe: ~1.2-1.5 (h=5, CSI1000)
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
from .small_cap_universe import apply_universe_history, load_universe


STRATEGY_VERSION = "v1"


def _zscore_components(panel: pd.DataFrame, components: dict[str, pd.Series]) -> pd.DataFrame:
    """Apply daily cross-sectional z-score to each component and compute the equal-weight score."""
    for name, values in components.items():
        panel[name] = values.groupby(panel.trade_date, group_keys=False).transform(zscore)
    panel["score"] = panel[list(components)].mean(axis=1)
    return panel


def _select_top(panel: pd.DataFrame, top_n: int) -> pd.DataFrame:
    """Sort by date+score descending and keep top N per day."""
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


def build_zhihu_gdhs_small_cap(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = 30,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the Zhihu + GDHS + Small-Cap fusion strategy.

    Factors (equal-weight composite):
    1. GDHS_cs: Cross-sectional -gdhs_count_current z-score
    2. lowTO:   -5-day mean turnover rate z-score
    3. narrow:  -5-day mean (high-low)/close z-score
    4. small:   -circ_mv_cny z-score

    Selection: Top-30 daily from CSI1000 universe
    Entry: next_vwap, Hold: 5 days, Role: Window
    """
    codes, universe_history = load_universe(data_provider, pool, start, end)
    request = DataRequest.build(start=start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Price-derived features: narrow range + turnover requiring daily_basic
    g = panel.groupby("stock_code", group_keys=False)
    panel["range_pct"] = (panel["high"] - panel["low"]) / panel["close"].replace(0, np.nan) * 100.0
    panel["narrow_5d"] = g["range_pct"].transform(lambda s: s.rolling(5, min_periods=3).mean())
    panel["narrow_5d"] = -panel["narrow_5d"]  # narrower = better

    # Load daily_basic for circ_mv_cny and turnover_rate_f_pct
    db = data_provider.read("daily_basic", request)
    panel = panel.merge(
        db[["stock_code", "trade_date", "circ_mv_cny", "turnover_rate_f_pct"]],
        on=["stock_code", "trade_date"], how="left", validate="one_to_one",
    )
    panel["turnover"] = pd.to_numeric(panel["turnover_rate_f_pct"], errors="coerce")
    # 5-day low turnover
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

    # Component definitions
    # GDHS now uses gdhs_score() composite from gdhs_factors.py:
    #   gdhs_cs (cross-sectional) + herfindahl (top-10 concentration) + change_mom (momentum)
    # This replaces the simple -gdhs_count_current zscore with a 3-factor GDHS composite.
    gdhs_composite = gdhs_score(panel)
    components = {
        "gdhs": gdhs_composite.reindex(panel.index) if gdhs_composite is not None else pd.Series(index=panel.index, dtype=float),
        "lowTO": panel["lowTO_5d"],
        "narrow": panel["narrow_5d"],
        "small": -pd.to_numeric(panel["circ_mv_cny"], errors="coerce"),
    }
    panel = _zscore_components(panel, components)
    panel = apply_universe_history(panel, universe_history)
    selected = _select_top(panel, top_n)

    # Known-at: GDHS is T_AFTER_CLOSE (same as daily_basic), stock_daily is T_CLOSE
    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "daily_basic", "gdhs.daily"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "zhihu_gdhs_small_cap", STRATEGY_VERSION, 5, "window",
        "local_contract_v1", "local_tushare:zhihu_gdhs_small_cap",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "small_cap_window"
    signals["alpha_tag"] = "gdhs_zhihu_small"
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = "gdhs_stale_data;gdhs_quarterly_forward_filled;capacity_small;regime_sensitive"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "zhihu_gdhs_small_cap"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
