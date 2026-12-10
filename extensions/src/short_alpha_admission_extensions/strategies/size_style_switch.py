"""Large-versus-micro style switch.

The large index is the equal-weight daily return of the 50 largest CSI300
members. The small index is the equal-weight return of liquid non-ST names
in the bottom 5 percent of circulating cap. The held side is the one with
the higher 89-session score, and only when that score is positive. Both
scores at or below zero go to cash. This is a disclosed difference from the
source, which stays invested in the less-negative side. This module does
not call the value or small-cap builders.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from .jq_complement_common import (
    apply_pool,
    attach_fina,
    emit_signals,
    load_price_panel,
    mark_tradable_flags,
    rebalance_dates,
    rolling_trend_score,
    signal_window,
    universe_codes,
)

STRATEGY_ID = "size_style_switch_v1"
STRATEGY_VERSION = "v1"
HOLD_DAYS = 5
TREND_WINDOW = 89
LARGE_BASKET = 10
SMALL_BASKET = 30


def _equal_weight_level(frame: pd.DataFrame) -> pd.Series:
    if frame.empty:
        return pd.Series(dtype=float)
    returns = frame.dropna(subset=["ret"]).groupby("trade_date")["ret"].mean().sort_index()
    return (1.0 + returns).cumprod()


def _style_side(large_score: float, small_score: float) -> str | None:
    if not np.isfinite(large_score) or not np.isfinite(small_score):
        return None
    if large_score <= 0.0 and small_score <= 0.0:
        return None
    if large_score == small_score:
        return None
    winner = large_score if large_score > small_score else small_score
    if winner <= 0.0:
        return None
    return "large" if large_score > small_score else "small"


def build_size_style_switch(
    root: Path,
    start: str,
    end: str | None,
    *,
    data_provider: object,
    trend_window: int = TREND_WINDOW,
    min_listed_sessions: int = 60,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    del root, kwargs
    codes, history = universe_codes(data_provider, "csi300", start, end)
    panel, _request = load_price_panel(
        data_provider, start, end, stock_codes=None, lookback_days=220, require_basics=True,
    )
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    if "circ_mv_cny" not in panel.columns:
        raise ValueError("daily_basic.circ_mv_cny is required")
    panel = mark_tradable_flags(panel, data_provider)
    panel["close"] = pd.to_numeric(panel["close"], errors="coerce")
    panel["ret"] = panel.groupby("stock_code")["close"].pct_change()
    large_universe = apply_pool(panel, history)
    if history.empty:
        large_universe = panel.loc[panel["stock_code"].isin(set(codes))].copy()
    if large_universe.empty:
        return pd.DataFrame(), pd.DataFrame()

    large_universe["mv_rank"] = large_universe.groupby("trade_date")["circ_mv_cny"].rank(
        ascending=False, method="first",
    )
    large_index_members = large_universe.loc[large_universe["mv_rank"].le(50)]
    large_level = _equal_weight_level(large_index_members)
    tradable = panel.loc[
        ~panel["excluded_board"]
        & ~panel["is_st"]
        & panel["listed_sessions"].ge(min_listed_sessions)
        & panel["amount_ma20"].notna()
    ].copy()
    amount_median = tradable.groupby("trade_date")["amount_ma20"].transform("median")
    liquid = tradable.loc[tradable["amount_ma20"].ge(amount_median)].copy()
    small_floor = liquid.groupby("trade_date")["circ_mv_cny"].transform(lambda series: series.quantile(0.05))
    small_index_members = liquid.loc[pd.to_numeric(liquid["circ_mv_cny"], errors="coerce").le(small_floor)]
    small_level = _equal_weight_level(small_index_members)
    large_score = rolling_trend_score(large_level, trend_window).rename("large_score")
    small_score = rolling_trend_score(small_level, trend_window).rename("small_score")
    scores = pd.concat([large_score, small_score], axis=1).dropna().reset_index()
    if "index" in scores.columns:
        scores = scores.rename(columns={"index": "trade_date"})
    scores["side"] = [
        _style_side(large, small)
        for large, small in zip(scores["large_score"], scores["small_score"], strict=True)
    ]
    scores = scores.loc[scores["side"].notna()].copy()
    if scores.empty:
        return pd.DataFrame(), pd.DataFrame()

    panel = attach_fina(
        panel,
        data_provider,
        end,
        ("roe_waa", "roa", "netprofit_yoy"),
        sorted(panel["stock_code"].unique()),
    )
    panel = panel.merge(scores, on="trade_date", how="inner")
    panel = signal_window(panel, start)
    panel = panel.loc[rebalance_dates(panel["trade_date"], "weekly")].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    roe = pd.to_numeric(panel["roe_waa"], errors="coerce")
    roa = pd.to_numeric(panel["roa"], errors="coerce")
    growth = pd.to_numeric(panel["netprofit_yoy"], errors="coerce")
    cap = pd.to_numeric(panel["circ_mv_cny"], errors="coerce")
    selected_days: list[pd.DataFrame] = []
    members_by_date = {
        pd.Timestamp(trade_date): set(group["stock_code"].astype(str))
        for trade_date, group in large_universe.groupby("trade_date", sort=False)
    }
    for trade_date, day in panel.groupby("trade_date", sort=True):
        side = str(day["side"].iloc[0])
        if side == "large":
            large_codes = members_by_date.get(pd.Timestamp(trade_date), set())
            book = day.loc[day["stock_code"].isin(large_codes)].copy()
            median_cap = pd.to_numeric(book["circ_mv_cny"], errors="coerce").median()
            book = book.loc[
                roe.loc[book.index].gt(0)
                & growth.loc[book.index].gt(0)
                & cap.loc[book.index].ge(median_cap)
            ]
            book = book.sort_values(["netprofit_yoy", "stock_code"], ascending=[False, True]).head(LARGE_BASKET)
        else:
            floor = pd.to_numeric(day["circ_mv_cny"], errors="coerce").quantile(0.20)
            book = day.loc[
                ~day["excluded_board"]
                & ~day["is_st"]
                & cap.loc[day.index].lt(floor)
                & roe.loc[day.index].gt(0)
                & roa.loc[day.index].gt(0)
            ].copy()
            book = book.sort_values(["circ_mv_cny", "stock_code"], ascending=[True, True]).head(SMALL_BASKET)
        if book.empty:
            continue
        book["score"] = book["large_score"] if side == "large" else book["small_score"]
        book["style_side"] = side
        selected_days.append(book)
        del trade_date
    if not selected_days:
        return pd.DataFrame(), pd.DataFrame()
    selected = pd.concat(selected_days, ignore_index=True)
    selected["trade_date"] = pd.to_datetime(selected["trade_date"])
    return emit_signals(
        selected,
        strategy_id=STRATEGY_ID,
        version=STRATEGY_VERSION,
        hold_days=HOLD_DAYS,
        signal_type="window",
        source_artifact="local_tushare:size_style_switch",
        defect_tags="synthetic_size_indexes;cash_when_both_scores_non_positive;external_unverified",
        beta_tag="size_style",
        alpha_tag="relative_trend_switch",
        provider=data_provider,
        datasets=["stock_daily", "daily_basic", "fina_indicator", "universe_csi300_pit"],
        daily_columns={"style_side": "style_side"},
    )
