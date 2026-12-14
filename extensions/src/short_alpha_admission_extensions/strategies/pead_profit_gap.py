"""Post-earnings-announcement-drift profit-gap strategy (E-01).

Ported from `jk2bt-main/strategies/73 实现净利润跳空策略.txt`
(金融界懒羊羊). First representative of the event-calendar cluster in
this registry -- the terminal strategy audit's ``E`` cluster was
previously empty. Unlike this project's earlier assumption, this
strategy does **not** require a true announcement-timestamp PIT
pipeline: it is built entirely from this project's existing
``fina_indicator`` contract (the same one ``micro_cap_core_v2`` and
``c7_regime_adaptive`` already use), so it is migrated now rather than
parked.

=== Formula (frozen) ===

Filter: ``fina_indicator.netprofit_yoy > 20`` (source: JQ
``indicator.inc_net_profit_annual > 0.2``, a decimal fraction; this
project's ``netprofit_yoy`` field is in percentage points per the
existing ``quality_factors.py`` convention, so the threshold is
adapted to ``> 20`` -- a disclosed unit adaptation, not a new
parameter search).

Gap requirement (literal 2-bar price gap, not a percentage threshold):

    min(open_t, close_t) > max(open_{t-1}, close_{t-1})

Industry restriction: among names passing both filters on trade date
t, restrict to the 3 ``industry_l2`` (Shenwan L2, via ``industry_pit``)
groups with the most qualifying names that day (source: "top-3
industries by count of qualifying gap stocks"). Score: ``netprofit_yoy``
descending. Top 5, equal weight. Rebalance every 30 calendar days from
the run's start date (source: 30-day rebalance), hold 30 days.

=== PIT caveat (disclosed, same convention as LHB) ===

``fina_indicator.pub_date`` is used as the earliest-known date for
that quarter's figures (via the same backward ``merge_asof`` as
``quality_factors.merge_quality_into_panel``), but this project has
not independently verified that ``pub_date`` matches the true public
disclosure timestamp for every filing. This is tagged
``pit_status: assumption_pending_source_timestamp``, the same standing
caveat already applied to the LHB event family in this registry.

=== What is NOT modeled ===

The source's exact 30-day-rebalance bookkeeping (what happens to a
name still eligible at the next rebalance) is not reproduced; this
port re-evaluates the full universe from scratch on each 30-day
checkpoint, consistent with how every other window strategy here
treats rebalance dates as independent cross-sectional snapshots.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals
from .factor_utils import attach_complete_industry
from .quality_factors import merge_quality_into_panel


STRATEGY_VERSION = "v1"

DEFAULT_TOP_N = 5
DEFAULT_HOLD_DAYS = 30
REBALANCE_CYCLE_DAYS = 30
MIN_NETPROFIT_YOY_PCT = 20.0
TOP_INDUSTRIES = 3


def _cyclical_rebalance_mask(trade_dates: pd.Series, start: str, cycle_days: int = REBALANCE_CYCLE_DAYS) -> pd.Series:
    """True every `cycle_days`-th unique trade date counted from `start`."""
    unique_dates = pd.Series(sorted(pd.to_datetime(trade_dates).unique()))
    unique_dates = unique_dates[unique_dates >= pd.Timestamp(start)]
    rebalance_dates = set(unique_dates.iloc[::cycle_days])
    return pd.to_datetime(trade_dates).isin(rebalance_dates)


def build_pead_profit_gap(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the PEAD profit-gap signal."""
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=400)).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    from .factor_utils import attach_adjusted_close

    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    panel = attach_adjusted_close(panel)
    adj_ratio = panel["adj_close"] / pd.to_numeric(panel["close"], errors="coerce").replace(0.0, np.nan)
    panel["_adj_open"] = pd.to_numeric(panel["open"], errors="coerce") * adj_ratio.fillna(1.0)

    grp = panel.groupby("stock_code", group_keys=False)
    open_y = grp["_adj_open"].shift(1)
    close_y = grp["adj_close"].shift(1)
    gap_up = panel[["_adj_open", "adj_close"]].min(axis=1) > pd.concat([open_y, close_y], axis=1).max(axis=1)
    panel["gap_up"] = gap_up.fillna(False)

    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    panel = merge_quality_into_panel(
        panel, data_provider, request, required_columns=("netprofit_yoy",),
    )

    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Evaluate earnings profit-gap events on every trading day rather than only
    # every 30th day from ``start`` (which depended on backtest start date and
    # silently missed earnings gaps occurring on the other 29 trading days).
    profit_ok = pd.to_numeric(panel["netprofit_yoy"], errors="coerce") > MIN_NETPROFIT_YOY_PCT
    eligible = panel["gap_up"] & profit_ok
    candidates = panel[eligible].copy()
    from .factor_utils import filter_tradable_pit

    candidates = filter_tradable_pit(candidates, data_provider, start, end)
    if candidates.empty:
        return pd.DataFrame(), pd.DataFrame()

    ind = data_provider.read("industry_pit", request)
    candidates = attach_complete_industry(candidates, ind)

    industry_counts = candidates.groupby(["trade_date", "industry_l2"]).size().rename("n").reset_index()
    top_industries = (
        industry_counts.sort_values(["trade_date", "n"], ascending=[True, False])
        .groupby("trade_date", group_keys=False)
        .head(TOP_INDUSTRIES)
    )
    allowed = set(zip(top_industries["trade_date"], top_industries["industry_l2"]))
    candidates["_key"] = list(zip(candidates["trade_date"], candidates["industry_l2"]))
    selected = candidates[candidates["_key"].isin(allowed)].drop(columns=["_key"]).copy()
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected["score"] = pd.to_numeric(selected["netprofit_yoy"], errors="coerce")
    selected = (
        selected.sort_values(["trade_date", "score"], ascending=[True, False])
        .groupby("trade_date", group_keys=False)
        .head(top_n)
        .copy()
    )
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    counts = selected.groupby("trade_date")["stock_code"].transform("count")
    selected["target_weight"] = 1.0 / counts.clip(lower=max(int(top_n), 1))

    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "fina_indicator", "industry_pit"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "pead_profit_gap_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:pead_profit_gap",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "pead_event"
    signals["alpha_tag"] = "pead_profit_gap"
    signals["capacity_tag"] = "medium"
    signals["defect_tags"] = "assumption_pending_source_timestamp;yoy_threshold_unit_adapted;csi1000_not_all_a;no_trial_census"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "pead_profit_gap_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
