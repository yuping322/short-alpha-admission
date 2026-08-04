"""Small-cap quality + flow + value fusion strategy.

4-factor equal-weight composite (no GDHS dependency):
1. small: -circ_mv_cny z-score (small cap premium)
2. flow: net_mf_volume_shares normalized (capital flow intensity)
3. value: -pb z-score (value premium within small cap)
4. stability: -turnover_rate_f z-score (low turnover = quality)

Rationale:
- Size + value is the most stable long-term premium pair in A-share small caps
- Net capital flow adds short-cycle timing without GDHS staleness risk
- Low turnover acts as quality/anti-junk filter
- All 4 factors from daily_basic + moneyflow (no GDHS dependency)

Expected:
- Rank IC: ~0.06-0.10 (size_flow_value from mining: 0.086)
- Sharpe: ~1.2-1.6 (h=5, CSI1000, 15bp cost)
- PnL corr with small_cap_enhanced: < 0.70 (orthogonal factor construct)
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.data import zscore
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission.schema import normalise_signals
from .small_cap_universe import apply_universe_history, load_universe


STRATEGY_VERSION = "v1"


def _rolling_price_volume_corr(panel: pd.DataFrame, window: int = 20) -> pd.Series:
    """Return -ts_corr(close, volume, 20) as a price-volume divergence signal."""
    pieces = []
    for _, group in panel.groupby("stock_code", sort=False):
        corr = group["close"].rolling(window, min_periods=10).corr(group["volume_shares"])
        pieces.append(corr)
    result = pd.concat(pieces).reindex(panel.index) if pieces else pd.Series(index=panel.index, dtype=float)
    return result


def build_small_cap_quality_flow_fusion(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = 25,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the small cap quality + flow + value fusion strategy.

    4-factor equal-weight composite, selection top-N from CSI1000.

    Parameters
    ----------
    root : Path
        Project root.
    start : str
        Start date (inclusive).
    end : str | None
        End date (inclusive).
    pool : str
        Universe pool (default csi1000).
    top_n : int
        Selection size per day.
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
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)

    # Load daily_basic: circ_mv_cny, pb, turnover_rate_f_pct
    basic = data_provider.read("daily_basic", request)
    panel = panel.merge(
        basic[["stock_code", "trade_date", "circ_mv_cny", "pb", "turnover_rate_f_pct"]],
        on=["stock_code", "trade_date"],
        how="left",
        validate="one_to_one",
    )

    # Load moneyflow: net_mf_volume_shares
    mf = data_provider.read("moneyflow", request)
    if not mf.empty and "net_mf_volume_shares" in mf.columns:
        panel = panel.merge(
            mf[["stock_code", "trade_date", "net_mf_volume_shares"]],
            on=["stock_code", "trade_date"],
            how="left",
            validate="one_to_one",
        )
    else:
        panel["net_mf_volume_shares"] = np.nan

    # --- Components (all z-scored cross-sectionally daily) ---
    # small: -circ_mv_cny
    panel["small_raw"] = -pd.to_numeric(panel["circ_mv_cny"], errors="coerce")

    # flow: net_mf_volume_shares (raw, not separated by sign)
    panel["flow_raw"] = pd.to_numeric(panel["net_mf_volume_shares"], errors="coerce").fillna(0.0)

    # value: -pb (lower PB = cheaper)
    panel["value_raw"] = -pd.to_numeric(panel["pb"], errors="coerce")

    # stability: -turnover_rate_f_pct (lower turnover = more stable/quality)
    panel["stability_raw"] = -pd.to_numeric(panel["turnover_rate_f_pct"], errors="coerce")

    components = {
        "small": panel["small_raw"],
        "flow": panel["flow_raw"],
        "value": panel["value_raw"],
        "stability": panel["stability_raw"],
    }

    for name, values in components.items():
        panel[name] = values.groupby(panel["trade_date"], group_keys=False).transform(zscore)

    # Equal-weight composite
    panel["score"] = (panel["small"] + panel["flow"] + panel["value"] + panel["stability"]) / 4.0

    # Apply PIT universe
    panel = apply_universe_history(panel, universe_history)

    # Select top-N per day
    selected = (
        panel.dropna(subset=["score"])
        .sort_values(["trade_date", "score"], ascending=[True, False])
        .groupby("trade_date", group_keys=False)
        .head(top_n)
        .copy()
    )
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = 1.0 / selected.groupby("trade_date")["stock_code"].transform("count")

    source_names = ["stock_daily", "daily_basic", "moneyflow"]
    selected["known_at"] = data_provider.known_at(source_names, selected["trade_date"])

    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "small_cap_quality_flow_fusion",
        STRATEGY_VERSION,
        5,
        "window",
        "local_contract_v1",
        "local_tushare:small_cap_quality_flow_fusion",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "small_cap_quality_flow"
    signals["alpha_tag"] = "size_flow_value_stability"
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = "capacity_small;regime_sensitive;moneyflow_dependency"

    daily = selected.groupby("trade_date").agg(
        n_names=("stock_code", "nunique"),
        mean_score=("score", "mean"),
    ).reset_index()
    daily["strategy_id"] = "small_cap_quality_flow_fusion"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived_full_metric_path"
    return signals, daily
