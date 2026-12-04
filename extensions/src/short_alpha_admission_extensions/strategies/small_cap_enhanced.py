"""Small-cap enhanced fusion strategy.

Combines the zhihu GDHS + lowTO + narrow + small factors with a
moneyflow technical composite to create a 5-factor small-cap strategy.

Factors (equal-weight composite):
1. GDHS_composite: gdhs_score() from gdhs_factors.py (3 sub-factors)
2. lowTO: -5-day mean turnover rate z-score
3. narrow: -5-day mean (high-low)/close z-score
4. small: -circ_mv_cny z-score
5. flow_tech: net moneyflow + anti price-volume correlation z-score

Research rationale:
- GDHS provides non-price informational edge (quarterly shareholder data)
- Zhihu factors (lowTO + narrow) are strongest in CSI2000 (IC=0.108)
- Small size provides traditional factor premium
- Moneyflow technical adds short-cycle repair timing signal
- The 5 factors are expected to have low inter-correlation (~0.10-0.35)

Expected composite Rank IC: ~0.10-0.15, Sharpe: ~1.3-1.6 (h=5, CSI1000)
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission.contracts.signals import normalise_signals
from .factor_utils import (
    flow_technical_factor,
    merge_required_features,
    rolling_price_volume_correlation,
    select_top,
    zscore_components,
)
from .gdhs_factors import gdhs_score
from .small_cap_universe import apply_universe_history, load_universe


STRATEGY_VERSION = "v1"


def build_small_cap_enhanced(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = 20,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build small-cap enhanced fusion strategy.

    Five factors (equal-weight composite), Top-20 daily selection.

    Parameters
    ----------
    root : Path
        Project root.
    start : str
        Start date (inclusive).
    end : str | None
        End date (inclusive).
    pool : str
        Universe pool.
    top_n : int
        Selection size (default 20, tighter than zhihu's 30).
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

    # Price-derived features
    g = panel.groupby("stock_code", group_keys=False)
    panel["range_pct"] = (
        (panel["high"] - panel["low"]) / panel["close"].replace(0, np.nan) * 100.0
    )
    panel["narrow_5d"] = g["range_pct"].transform(
        lambda s: s.rolling(5, min_periods=3).mean()
    )
    panel["narrow_5d"] = -panel["narrow_5d"]

    # Rolling price-volume correlation for flow_tech component
    panel["ret_1d"] = g["close"].pct_change()
    panel["pv_corr20"] = rolling_price_volume_correlation(panel)

    # Load daily_basic
    db = data_provider.read("daily_basic", request)
    panel = merge_required_features(
        panel,
        db,
        ["circ_mv_cny", "turnover_rate_f_pct"],
        dataset_id="daily_basic",
        coverage="available",
    )
    panel["turnover"] = pd.to_numeric(panel["turnover_rate_f_pct"], errors="coerce")

    # Low turnover (5-day mean)
    g2 = panel.groupby("stock_code", group_keys=False)
    panel["lowTO_5d"] = -g2["turnover"].transform(
        lambda s: s.rolling(5, min_periods=3).mean()
    )

    # Load moneyflow for flow_tech component
    mf = data_provider.read("moneyflow", request)
    panel = merge_required_features(
        panel,
        mf,
        ["net_mf_amount_cny"],
        dataset_id="moneyflow",
        coverage="available",
    )
    amount = pd.to_numeric(panel["amount_cny"], errors="coerce").replace(0, np.nan)
    panel["flow_intensity"] = (
        pd.to_numeric(panel["net_mf_amount_cny"], errors="coerce") / amount
    )

    # Load GDHS data
    gdhs = data_provider.read("gdhs.daily", request)
    panel = merge_required_features(
        panel,
        gdhs,
        ["gdhs_count_current", "top10_herfindahl", "gdhs_change_pct"],
        dataset_id="gdhs.daily",
        coverage="available",
    )

    # Restrict to PIT constituents before any cross-sectional winsorization or z-scoring.
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Component definitions
    gdhs_composite = gdhs_score(panel)
    components = {
        "gdhs": gdhs_composite.reindex(panel.index)
        if gdhs_composite is not None
        else pd.Series(index=panel.index, dtype=float),
        "lowTO": panel["lowTO_5d"],
        "narrow": panel["narrow_5d"],
        "small": -pd.to_numeric(panel["circ_mv_cny"], errors="coerce"),
        "flow_tech": flow_technical_factor(panel),
    }
    panel = zscore_components(panel, components, require_complete=True)
    selected = select_top(panel, top_n)

    # Known-at
    sources = ["stock_daily", "daily_basic", "moneyflow", "gdhs.daily"]
    selected["known_at"] = data_provider.known_at(sources, selected["trade_date"])

    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "small_cap_enhanced",
        STRATEGY_VERSION,
        5,
        "window",
        "local_contract_v1",
        "local_tushare:small_cap_enhanced",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "small_cap_enhanced"
    signals["alpha_tag"] = "gdhs_zhihu_small_flow"
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = (
        "gdhs_stale_data;gdhs_quarterly_forward_filled;"
        "capacity_small;regime_sensitive;moneyflow_dependency"
    )

    daily = (
        selected.groupby("trade_date")
        .agg(n_names=("stock_code", "nunique"))
        .reset_index()
    )
    daily["strategy_id"] = "small_cap_enhanced"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
