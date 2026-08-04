"""Money-flow family strategy builders for the admission system.

This module provides five strategy builders based on the moneyflow research:

1. moneyflow_repair (v2_local_tushare) — Original frozen formula; kept for
   reproducibility.  flow + structure composite, top-30 CSI1000, D5 VWAP.

2. structure_repair (v1) — Drops the moneyflow component entirely.  Research
   shows the structure layer (value + stable + lowvol + lowturn + small) is
   stronger (research Rank IC 0.093 vs 0.087; lockbox flow_stable_value_turn 0.087/1.96/0.072).  This is
   the recommended main leg.

3. moneyflow_confirm (v1) — Pure moneyflow overlay.  Top-10 stocks by
   normalised net-flow strength.  Tiny allocation — acts as weight adjustment
   on top of structure_repair selections.

4. flow_netmf_tech (v1) — Offensive short-cycle repair.  Net moneyflow +
   negative price-volume short-term correlation.  Aggressive short-cycle; cost sensitive.
   turnover; cost sensitive.  Window role, small allocation.

5. flow_calm_flow_turn (v1) — Defensive repair.  Long-period low volatility,
   VWAP proximity, low crowding.  Steadier but slower.  Overlay role.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.data import zscore
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission.schema import normalise_signals


STRATEGY_VERSION = "v2_local_tushare"
STRUCTURE_VERSION = "v1"
MONEYFLOW_CONFIRM_VERSION = "v1"
FLOW_NETMF_TECH_VERSION = "v1"
FLOW_CALM_FLOW_TURN_VERSION = "v1"


def _rolling_price_volume_correlation(panel: pd.DataFrame) -> pd.Series:
    """Return an index-aligned rolling correlation without groupby.apply shape changes."""
    pieces = []
    for _, group in panel.groupby("stock_code", sort=False):
        pieces.append(group["close"].rolling(20, min_periods=10).corr(group["volume_shares"]))
    return pd.concat(pieces).reindex(panel.index) if pieces else pd.Series(index=panel.index, dtype=float)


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


def build_moneyflow_repair(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = 30,
    *,
    data_provider: MarketDataProvider,
        **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the frozen v1 formula from the canonical Local Tushare contract.

    This migration deliberately leaves the factor formula and selection count
    untouched.  Source units and availability timestamps are now explicit.
    """
    codes = data_provider.universe(pool, as_of=end or start)
    request = DataRequest.build(start=start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    g = panel.groupby("stock_code", group_keys=False)
    panel["ret_1d"] = g.close.pct_change()
    panel["vol20"] = g.ret_1d.transform(lambda s: s.rolling(20, min_periods=10).std())
    panel["pv_corr20"] = _rolling_price_volume_correlation(panel)
    db = data_provider.read("daily_basic", request)
    panel = panel.merge(
        db[["stock_code", "trade_date", "pb", "circ_mv_cny", "turnover_rate_f_pct"]],
        on=["stock_code", "trade_date"], how="left", validate="one_to_one",
    )
    mf = data_provider.read("moneyflow", request)
    panel = panel.merge(
        mf[["stock_code", "trade_date", "net_mf_amount_cny", "net_mf_volume_shares"]],
        on=["stock_code", "trade_date"], how="left", validate="one_to_one",
    )
    panel["turnover"] = pd.to_numeric(panel["turnover_rate_f_pct"], errors="coerce")
    panel["flow"] = pd.to_numeric(panel["net_mf_amount_cny"], errors="coerce") / pd.to_numeric(panel["amount_cny"], errors="coerce").replace(0, np.nan)
    components = {
        "flow": panel.flow,
        "value": -pd.to_numeric(panel.get("pb"), errors="coerce"),
        "stable": -panel.pv_corr20,
        "lowvol": -panel.vol20,
        "lowturn": -panel.turnover,
        "small": -pd.to_numeric(panel["circ_mv_cny"], errors="coerce"),
    }
    panel = _zscore_components(panel, components)
    # Future returns belong to the shared accounting layer, never to signal construction.
    selected = _select_top(panel, top_n)
    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "daily_basic", "moneyflow"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "moneyflow_repair",
        STRATEGY_VERSION,
        5,
        "window",
        "local_contract_v1",
        "local_tushare:moneyflow_daily_basic_structure",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "repair_window"
    signals["alpha_tag"] = "structure_with_flow_confirm"
    signals["capacity_tag"] = "small_medium"
    signals["defect_tags"] = "moneyflow_short_history;structure_exposure;reversal_risk"
    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "moneyflow_repair"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "external_research"
    return signals, daily


def build_structure_repair(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = 30,
    *,
    data_provider: MarketDataProvider,
        **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Structure-only repair: value + stable pv + low vol + low turnover + small cap.

    Drops the moneyflow component that the current moneyflow_repair includes.
    Research shows this structure-only version is stronger (Rank IC 0.093 vs 0.087)
    and does not depend on the short-history moneyflow cache.
    """
    codes = data_provider.universe(pool, as_of=end or start)
    request = DataRequest.build(start=start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    g = panel.groupby("stock_code", group_keys=False)
    panel["ret_1d"] = g.close.pct_change()
    panel["vol20"] = g.ret_1d.transform(lambda s: s.rolling(20, min_periods=10).std())
    panel["pv_corr20"] = _rolling_price_volume_correlation(panel)
    db = data_provider.read("daily_basic", request)
    panel = panel.merge(
        db[["stock_code", "trade_date", "pb", "circ_mv_cny", "turnover_rate_f_pct"]],
        on=["stock_code", "trade_date"], how="left", validate="one_to_one",
    )
    panel["turnover"] = pd.to_numeric(panel["turnover_rate_f_pct"], errors="coerce")
    # Moneyflow is intentionally NOT loaded — structure is the main driver.
    components = {
        "value": -pd.to_numeric(panel.get("pb"), errors="coerce"),
        "stable": -panel.pv_corr20,
        "lowvol": -panel.vol20,
        "lowturn": -panel.turnover,
        "small": -pd.to_numeric(panel["circ_mv_cny"], errors="coerce"),
    }
    panel = _zscore_components(panel, components)
    selected = _select_top(panel, top_n)
    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "daily_basic"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "structure_repair", STRUCTURE_VERSION, 5, "window",
        "local_contract_v1", "local_tushare:structure_only",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "repair_window"
    signals["alpha_tag"] = "structure_only"
    signals["capacity_tag"] = "small_medium"
    signals["defect_tags"] = "structure_exposure;reversal_risk"
    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "structure_repair"
    daily["strategy_version"] = STRUCTURE_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily


def build_moneyflow_confirm(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = 20,
    *,
    data_provider: MarketDataProvider,
        **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Multiplicative moneyflow confirmation overlay for structure_repair.

    Selects the top N stocks by normalised net-flow intensity
    (net_mf_amount_cny / amount_cny) and outputs a boost_factor that
    the runner's Phase 2 multiplies onto core strategy target_weight.
    Research shows raw moneyflow alone has near-zero standalone IC (0.005),
    so this is NOT an independent alpha source — it is a thin weight
    adjustment layer on top of structure_repair selections.

    Known limitation: moneyflow_only has Rank IC 0.005 and Sharpe -0.024
    standalone (ablation result).  The overlay value comes from boosting
    structure_repair weights on stocks with strongest flow confirmation.
    """
    codes = data_provider.universe(pool, as_of=end or start)
    request = DataRequest.build(start=start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    mf = data_provider.read("moneyflow", request)
    panel = panel.merge(
        mf[["stock_code", "trade_date", "net_mf_amount_cny"]],
        on=["stock_code", "trade_date"], how="left", validate="one_to_one",
    )
    panel["flow"] = pd.to_numeric(panel["net_mf_amount_cny"], errors="coerce") / pd.to_numeric(panel["amount_cny"], errors="coerce").replace(0, np.nan)
    components = {
        "flow": panel.flow,
    }
    panel = _zscore_components(panel, components)
    selected = _select_top(panel, top_n)
    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "moneyflow"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "moneyflow_confirm", MONEYFLOW_CONFIRM_VERSION, 5, "window",
        "local_contract_v1", "local_tushare:moneyflow_only",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "flow_confirm"
    signals["alpha_tag"] = "moneyflow_only"
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = "moneyflow_short_history;weak_standalone_alpha;high_turnover_candidate"

    # Multiplicative overlay: map flow z-score to boost_factor.
    # On non-matching core rows the runner defaults boost_factor to 1.0 (no change).
    signals["boost_factor"] = (1.0 + signals["score"].clip(lower=0, upper=3) / 5.0).fillna(1.0)

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "moneyflow_confirm"
    daily["strategy_version"] = MONEYFLOW_CONFIRM_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily


def build_flow_netmf_tech(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = 20,
    *,
    data_provider: MarketDataProvider,
        **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Offensive short-cycle repair: net moneyflow + negative price-volume correlation.

    Research formula: rank(zscore(net_mf_vol) + zscore(-ts_corr(close, volume, 20))).
    Rank IC 0.043, Sharpe 1.95, Turnover 0.126.
    Higher turnover and cost sensitive — suitable as a small Window carve-out
    during active repair windows.
    """
    codes = data_provider.universe(pool, as_of=end or start)
    request = DataRequest.build(start=start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel["pv_corr20"] = _rolling_price_volume_correlation(panel)
    mf = data_provider.read("moneyflow", request)
    panel = panel.merge(
        mf[["stock_code", "trade_date", "net_mf_volume_shares"]],
        on=["stock_code", "trade_date"], how="left", validate="one_to_one",
    )
    components = {
        "flow": pd.to_numeric(panel["net_mf_volume_shares"], errors="coerce"),
        "anti_corr": -panel.pv_corr20,
    }
    panel = _zscore_components(panel, components)
    selected = _select_top(panel, top_n)
    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "moneyflow"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "flow_netmf_tech", FLOW_NETMF_TECH_VERSION, 5, "window",
        "local_contract_v1", "local_tushare:flow_netmf_tech",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "offensive_repair"
    signals["alpha_tag"] = "flow_anti_corr"
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = "moneyflow_short_history;cost_sensitive;high_turnover;capacity_small"
    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "flow_netmf_tech"
    daily["strategy_version"] = FLOW_NETMF_TECH_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily


def build_flow_calm_flow_turn(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = 20,
    *,
    data_provider: MarketDataProvider,
        **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Defensive repair: long-period low volatility + VWAP proximity + low crowding.

    Research formula: rank(zscore(net_mf_vol) + zscore(negate(ts_std(returns, 60)))
    + zscore(negate(abs(close / vwap - 1))) + zscore(negate(turnover_rate_f))
    + zscore(negate(circ_mv))).

    Rank IC 0.085, Sharpe 1.87, Turnover 0.141.
    Steadier and more consistent than the offensive variant.
    Emphasises calm, low-crowding stocks with steady price structure.
    Suitable as a low-weight always-on overlay (3-5% allocation).
    """
    codes = data_provider.universe(pool, as_of=end or start)
    request = DataRequest.build(start=start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    g = panel.groupby("stock_code", group_keys=False)
    panel["ret_1d"] = g.close.pct_change()
    panel["vol60"] = g.ret_1d.transform(lambda s: s.rolling(60, min_periods=30).std())
    panel["vwap_dist"] = abs(panel["close"] / panel["vwap"].replace(0, np.nan) - 1)
    mf = data_provider.read("moneyflow", request)
    panel = panel.merge(
        mf[["stock_code", "trade_date", "net_mf_volume_shares"]],
        on=["stock_code", "trade_date"], how="left", validate="one_to_one",
    )
    db = data_provider.read("daily_basic", request)
    panel = panel.merge(
        db[["stock_code", "trade_date", "circ_mv_cny", "turnover_rate_f_pct"]],
        on=["stock_code", "trade_date"], how="left", validate="one_to_one",
    )
    panel["turnover"] = pd.to_numeric(panel["turnover_rate_f_pct"], errors="coerce")
    components = {
        "flow": pd.to_numeric(panel["net_mf_volume_shares"], errors="coerce"),
        "lowvol60": -panel.vol60,
        "near_vwap": -panel.vwap_dist,
        "lowcrowd": -panel.turnover,
        "small": -pd.to_numeric(panel["circ_mv_cny"], errors="coerce"),
    }
    panel = _zscore_components(panel, components)
    selected = _select_top(panel, top_n)
    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "daily_basic", "moneyflow"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "flow_calm_flow_turn", FLOW_CALM_FLOW_TURN_VERSION, 5, "window",
        "local_contract_v1", "local_tushare:flow_calm_flow_turn",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "defensive_repair"
    signals["alpha_tag"] = "calm_flow_structure"
    signals["capacity_tag"] = "small_medium"
    signals["defect_tags"] = "moneyflow_short_history;slow_in_strong_trend;capacity_medium"
    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "flow_calm_flow_turn"
    daily["strategy_version"] = FLOW_CALM_FLOW_TURN_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
