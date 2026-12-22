"""Industry breadth rotation strategy (SW L2).

Rotates into industries whose internal breadth (fraction of member stocks
above their own MA20) is highest -- a "participation is broadening"
signal, complementary to and economically opposite the
industry_reversal_v1 strategy (one buys beaten-down industries, this buys
industries with improving breadth). From webcli's audit
(merged_master_table.md #92, "申万行业成分股中站上MA20比例"), flagged as a
"unique industry-rotation alpha source"; it was NOT OOS-tested there, so
this is exploratory -- the admission run is its first evidence.

=== Domain / feasibility ===

Uses SW L2 membership (this project's only industry level) + per-stock
close. Fully computable from existing data. A stock's score is its
industry's breadth (as of yesterday); the highest-breadth industries'
stocks are bought equal-weight.

Selection: CSI1000, Top-N stocks by their industry breadth, equal weight,
hold 15 days.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals
from .industry_signals import attach_industry, industry_breadth_ma20


STRATEGY_VERSION = "v1"

DEFAULT_TOP_N = 60
DEFAULT_HOLD_DAYS = 15
BREADTH_WINDOW = 20


def build_industry_breadth_rotation(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the industry breadth rotation signal."""
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=int(BREADTH_WINDOW * 3))).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    panel = attach_industry(panel, data_provider, request)

    breadth = industry_breadth_ma20(panel, BREADTH_WINDOW)
    panel = panel.merge(breadth, on=["trade_date", "industry_l2"], how="left")
    panel["score"] = panel["ind_breadth"]

    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    panel = panel[panel["industry_l2"] != "UNKNOWN"]
    panel = panel.dropna(subset=["score"])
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
        ["stock_daily", "industry_pit"], selected["trade_date"]
    )
    from .factor_utils import filter_tradable_pit
    selected = filter_tradable_pit(selected, data_provider, start, end)
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "industry_breadth_rotation_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:industry_breadth_rotation",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "industry_breadth"
    signals["alpha_tag"] = "industry_breadth_rotation"
    signals["capacity_tag"] = "large"
    signals["defect_tags"] = "sw_l2_not_l1;breadth_not_oos_tested;no_trial_census;momentum_direction_bet"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "industry_breadth_rotation_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
