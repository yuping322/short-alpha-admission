"""Breadth-gated small-cap sleeve.

The top four SW L2 industries by the share of members above their own
20-session average decide whether the book is invested. Banks, nonferrous
metals, steel and coal in that leader set move the sleeve to cash. Otherwise
it holds the smallest circulating-cap names that clear the ROE and ROA floors.
It does not call the small-cap value builder.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from .jq_complement_common import (
    ROA_MIN_PCT,
    ROE_MIN_PCT,
    attach_fina,
    emit_signals,
    is_spoiler_industry,
    load_price_panel,
    mark_tradable_flags,
    percent_cutoff,
    rebalance_dates,
    signal_window,
    with_industry,
)

STRATEGY_ID = "breadth_gated_small_cap_v1"
STRATEGY_VERSION = "v1"
HOLD_DAYS = 5
TOP_INDUSTRIES = 4
STOCK_NUM = 10


def build_breadth_gated_small_cap(
    root: Path,
    start: str,
    end: str | None,
    *,
    data_provider: object,
    stock_num: int = STOCK_NUM,
    min_listed_sessions: int = 60,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    del root, kwargs
    panel, request = load_price_panel(
        data_provider, start, end, stock_codes=None, lookback_days=180, require_basics=True,
    )
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    if "circ_mv_cny" not in panel.columns:
        raise ValueError("daily_basic.circ_mv_cny is required")
    panel = with_industry(panel, data_provider, request)
    panel = mark_tradable_flags(panel, data_provider)
    panel["close"] = pd.to_numeric(panel["close"], errors="coerce")
    panel["ma20"] = panel.groupby("stock_code")["close"].transform(
        lambda series: series.rolling(20, min_periods=20).mean(),
    )
    tradable = panel.loc[
        ~panel["excluded_board"]
        & ~panel["is_st"]
        & panel["listed_sessions"].ge(min_listed_sessions)
        & panel["ma20"].notna()
        & panel["amount_ma20"].notna()
    ].copy()
    if tradable.empty:
        return pd.DataFrame(), pd.DataFrame()
    amount_floor = tradable.groupby("trade_date")["amount_ma20"].transform(lambda series: series.quantile(0.20))
    tradable = tradable.loc[tradable["amount_ma20"].ge(amount_floor)].copy()
    if tradable.empty:
        return pd.DataFrame(), pd.DataFrame()

    tradable["above_ma"] = tradable["close"].gt(tradable["ma20"])
    breadth = (
        tradable.groupby(["trade_date", "industry_l2"], as_index=False)
        .agg(breadth=("above_ma", "mean"), members=("stock_code", "nunique"))
    )
    breadth = breadth.loc[breadth["members"].ge(1) & breadth["industry_l2"].astype(str).ne("UNKNOWN")]
    breadth["rank"] = breadth.groupby("trade_date")["breadth"].rank(ascending=False, method="first")
    leaders = breadth.loc[breadth["rank"].le(TOP_INDUSTRIES)].copy()
    leaders["spoiler"] = leaders["industry_l2"].map(is_spoiler_industry)
    blocked = set(leaders.loc[leaders["spoiler"], "trade_date"])

    tradable = attach_fina(
        tradable,
        data_provider,
        end,
        ("roe_waa", "roa"),
        sorted(tradable["stock_code"].unique()),
    )
    roe_cut = percent_cutoff(tradable["roe_waa"], ROE_MIN_PCT)
    roa_cut = percent_cutoff(tradable["roa"], ROA_MIN_PCT)
    eligible = tradable.loc[
        pd.to_numeric(tradable["roe_waa"], errors="coerce").gt(roe_cut)
        & pd.to_numeric(tradable["roa"], errors="coerce").gt(roa_cut)
        & pd.to_numeric(tradable["circ_mv_cny"], errors="coerce").gt(0)
        & ~tradable["trade_date"].isin(blocked)
    ].copy()
    eligible = signal_window(eligible, start)
    eligible = eligible.loc[rebalance_dates(eligible["trade_date"], "weekly")].copy()
    if eligible.empty:
        return pd.DataFrame(), pd.DataFrame()
    eligible["score"] = -pd.to_numeric(eligible["circ_mv_cny"], errors="coerce")
    selected = (
        eligible.sort_values(["trade_date", "circ_mv_cny", "stock_code"], ascending=[True, True, True])
        .groupby("trade_date", group_keys=False)
        .head(stock_num)
    )
    return emit_signals(
        selected,
        strategy_id=STRATEGY_ID,
        version=STRATEGY_VERSION,
        hold_days=HOLD_DAYS,
        signal_type="window",
        source_artifact="local_tushare:breadth_gated_small_cap",
        defect_tags="sw_l2_not_l1;no_sme_index;roe_pct_15;roa_pct_10;unclassified_sw_dropped;external_unverified",
        beta_tag="breadth_gate",
        alpha_tag="smallest_profitable_cap",
        provider=data_provider,
        datasets=["stock_daily", "daily_basic", "industry_pit", "fina_indicator"],
    )
