"""Pure small market-cap baseline strategy.

Single-factor strategy selecting the smallest-cap stocks in CSI1000.
Serves as a performance baseline for all other small-cap strategies.

Factor: -circ_mv_cny (cross-sectional z-score)
Selection: Top 30 daily from CSI1000
Entry: next_vwap, Hold: 5 days, Role: Window

Expected Rank IC: ~0.03-0.06 (pure size premium in CSI1000)
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from short_alpha_admission.data import zscore
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals
from .factor_utils import merge_required_features


STRATEGY_VERSION = "v1"


def build_pure_small_mv(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = 30,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build pure small-cap baseline strategy.

    Parameters
    ----------
    root : Path
        Project root required by the strategy builder protocol.
    start : str
        Start date (inclusive).
    end : str | None
        End date (inclusive).
    pool : str
        Universe pool (default "csi1000").
    top_n : int
        Number of stocks to select per trade date (default 30).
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

    # Load daily_basic for circ_mv_cny
    db = data_provider.read("daily_basic", request)
    panel = merge_required_features(
        panel, db, ["circ_mv_cny"], dataset_id="daily_basic",
    )

    # Small-cap factor: -circ_mv_cny z-score
    components = {
        "small": -pd.to_numeric(panel["circ_mv_cny"], errors="coerce"),
    }
    for name, values in components.items():
        panel[name] = values.groupby(panel.trade_date, group_keys=False).transform(zscore)

    panel["score"] = panel["small"]

    # Selection: Top N per day
    panel = panel.dropna(subset=["score"])
    selected = (
        panel.sort_values(["trade_date", "score"], ascending=[True, False])
        .groupby("trade_date", group_keys=False)
        .head(top_n)
        .copy()
    )
    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = 1.0 / selected.groupby("trade_date")["stock_code"].transform("count")

    # Known-at
    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "daily_basic"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "pure_small_mv", STRATEGY_VERSION, 5, "window",
        "local_contract_v1", "local_tushare:pure_small_mv",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "small_cap_pure"
    signals["alpha_tag"] = "pure_small_mv"
    signals["capacity_tag"] = "medium"
    signals["defect_tags"] = "single_factor;size_drawdown;regime_sensitive"

    # Daily summary
    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "pure_small_mv"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
