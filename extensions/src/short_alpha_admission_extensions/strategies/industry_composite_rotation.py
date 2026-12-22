"""Industry composite rotation strategy (port of analysis_v2 H_eps_reversal).

The recommended strategy from analysis_v2's industry-rotation research
(docs/research/industry_rotation_outcome.md). Two layers:

  Layer 1 (industry): composite_3f = z(mom_60d) - z(crowding) + 0.5*z(prosperity)
    -> pick the weakest ("bottom") industries: low momentum (reversal),
       low crowding (avoid crowded), high prosperity (earnings growth).
  Layer 2 (stock):    score = 0.5*rank(netprofit_yoy) + 0.5*rank(-ret_20d)
    -> within the selected industries, pick top stocks.

Rebalance 20d, hold 20d. Full-period 2020-2026 evidence (source):
+15.64% annual / Sharpe 0.691 / MDD -29.68% (vs equal-weight
+4.13%/0.289/-45%), IS Sharpe 0.495 -> OOS Sharpe 1.539 (OOS beats IS,
non-overfit), and an ablation showing the industry-reversal layer is
essential (removing it drops to -6.92%).

=== Two documented substitutions ===

1. SW L2 not L1: analysis_v2 used ~31 SW L1 industries and picked the
   bottom-3. This project only has SW L2 (~91 industries), so the
   industry layer keeps the bottom ``BOTTOM_INDUSTRY_PCT`` (default 20%)
   of industries by composite_3f rather than a fixed bottom-3.
2. EPS growth proxied by ``netprofit_yoy``: the source used a per-stock
   YoY-EPS growth; this project's ``fina_indicator`` exposes
   ``netprofit_yoy`` (net-profit YoY), used as the growth proxy for both
   the industry prosperity aggregate and the stock-layer growth term.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from short_alpha_admission.data import zscore
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals
from .industry_signals import (
    attach_industry,
    industry_cum_return,
    industry_crowding,
    industry_prosperity,
)
from .quality_factors import merge_quality_into_panel


STRATEGY_VERSION = "v1"

DEFAULT_TOP_N = 30
DEFAULT_HOLD_DAYS = 20
MOM_WINDOW = 60
REVERSAL_WINDOW = 20
BOTTOM_INDUSTRY_PCT = 0.20


def _industry_composite_3f(panel: pd.DataFrame) -> pd.DataFrame:
    """composite_3f per (trade_date, industry_l2): z(mom60) - z(crowding) + 0.5*z(prosperity).

    Lower composite = weaker/target industry. Returns long frame
    [trade_date, industry_l2, composite_3f].
    """
    mom = industry_cum_return(panel, MOM_WINDOW).rename(columns={"ind_cum_ret": "mom60"})
    crd = industry_crowding(panel)
    pros = industry_prosperity(panel)
    merged = mom.merge(crd, on=["trade_date", "industry_l2"], how="outer")
    merged = merged.merge(pros, on=["trade_date", "industry_l2"], how="outer")

    def _z(col: pd.Series, group: pd.Series) -> pd.Series:
        return col.groupby(group, group_keys=False).transform(zscore)

    z_mom = _z(pd.to_numeric(merged["mom60"], errors="coerce"), merged["trade_date"]).fillna(0.0)
    z_crd = _z(pd.to_numeric(merged["ind_crowding"], errors="coerce"), merged["trade_date"]).fillna(0.0)
    z_pros = _z(pd.to_numeric(merged["ind_prosperity"], errors="coerce"), merged["trade_date"]).fillna(0.0)
    merged["composite_3f"] = z_mom - z_crd + 0.5 * z_pros
    return merged[["trade_date", "industry_l2", "composite_3f"]]


def build_industry_composite_rotation(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the industry composite rotation (H_eps_reversal) signal."""
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=int(MOM_WINDOW * 2.2))).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    from .factor_utils import attach_adjusted_close

    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    panel = attach_adjusted_close(panel)
    panel["_ret20"] = panel.groupby("stock_code", group_keys=False)["adj_close"].transform(
        lambda x: x.pct_change(REVERSAL_WINDOW, fill_method=None)
    )
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    panel = attach_industry(panel, data_provider, request)
    panel = merge_quality_into_panel(
        panel, data_provider, request, required_columns=("netprofit_yoy",),
    )

    # Layer 1: industry composite_3f -> keep the bottom pct of industries.
    comp = _industry_composite_3f(panel)
    comp = comp.dropna(subset=["composite_3f"])
    comp["_rank"] = comp.groupby("trade_date")["composite_3f"].rank(pct=True)
    comp["is_target_industry"] = comp["_rank"] <= BOTTOM_INDUSTRY_PCT
    panel = panel.merge(
        comp[["trade_date", "industry_l2", "is_target_industry"]],
        on=["trade_date", "industry_l2"], how="left",
    )

    # Layer 2: stock score within target industries.
    ret20 = panel["_ret20"]
    yoy = pd.to_numeric(panel.get("netprofit_yoy"), errors="coerce")
    panel["_yoy_rank"] = yoy.groupby(panel["trade_date"], group_keys=False).rank(pct=True)
    panel["_rev_rank"] = (-ret20).groupby(panel["trade_date"], group_keys=False).rank(pct=True)
    panel["score"] = 0.5 * panel["_yoy_rank"] + 0.5 * panel["_rev_rank"]

    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    panel = panel[panel["is_target_industry"].fillna(False) & (panel["industry_l2"] != "UNKNOWN")]
    panel = panel.dropna(subset=["score"])
    from .factor_utils import filter_tradable_pit

    panel = filter_tradable_pit(panel, data_provider, start, end)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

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

    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "industry_pit", "daily_basic", "fina_indicator"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "industry_composite_rotation_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:industry_composite_rotation",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "industry_rotation_reversal"
    signals["alpha_tag"] = "industry_composite_eps_reversal"
    signals["capacity_tag"] = "large"
    signals["defect_tags"] = "sw_l2_not_l1;eps_growth_proxied_by_netprofit_yoy;no_in_project_recompute"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "industry_composite_rotation_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
