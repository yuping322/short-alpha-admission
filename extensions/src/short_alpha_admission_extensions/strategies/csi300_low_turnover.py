"""Quiet liquid names inside CSI300.

The public note ranks the whole market by low PB and by small cap, then by
turnover. Those two legs overlap the value and small-cap sleeves already in
the book. This strategy keeps the turnover ranking and applies it only to
CSI300 members whose recent amount is at least the member median.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from .jq_complement_common import (
    apply_pool,
    emit_signals,
    load_price_panel,
    mark_tradable_flags,
    rebalance_dates,
    signal_window,
    universe_codes,
)

STRATEGY_ID = "csi300_low_turnover_v1"
STRATEGY_VERSION = "v1"
HOLD_DAYS = 20
TOP_N = 20
TURNOVER_WINDOW = 60
AMOUNT_WINDOW = 20
MIN_NAMES = 5


def build_csi300_low_turnover(
    root: Path,
    start: str,
    end: str | None,
    *,
    data_provider: object,
    top_n: int = TOP_N,
    turnover_window: int = TURNOVER_WINDOW,
    amount_window: int = AMOUNT_WINDOW,
    min_names: int = MIN_NAMES,
    pool: str = "csi300",
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    del root, kwargs
    codes, history = universe_codes(data_provider, pool, start, end)
    panel, _request = load_price_panel(
        data_provider, start, end, stock_codes=codes, lookback_days=180, require_basics=True,
    )
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = apply_pool(panel, history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    required = {"turnover_rate_f_pct", "amount_cny"}
    missing = required.difference(panel.columns)
    if missing:
        raise ValueError(f"daily_basic/stock_daily columns {sorted(missing)} are required")
    panel = mark_tradable_flags(panel, data_provider)
    panel["turnover"] = pd.to_numeric(panel["turnover_rate_f_pct"], errors="coerce")
    turn_min = 40 if turnover_window >= 60 else turnover_window
    panel["turnover_ma"] = panel.groupby("stock_code")["turnover"].transform(
        lambda series: series.rolling(turnover_window, min_periods=turn_min).mean(),
    )
    panel["amount_ma"] = panel.groupby("stock_code")["amount_cny"].transform(
        lambda series: series.rolling(amount_window, min_periods=amount_window).mean(),
    )
    window = signal_window(panel, start)
    if window.empty:
        return pd.DataFrame(), pd.DataFrame()
    flags = rebalance_dates(window["trade_date"], "monthly")
    chosen: list[pd.DataFrame] = []
    for _date, day in window.loc[flags.to_numpy()].groupby("trade_date", sort=True):
        tradable = day.loc[~day["is_st"].fillna(False)]
        floor = tradable["amount_ma"].median()
        keep = tradable.loc[
            tradable["amount_ma"].ge(floor)
            & tradable["turnover_ma"].gt(0)
            & tradable["turnover_ma"].notna()
        ]
        ranked = keep.sort_values(["turnover_ma", "stock_code"], ascending=[True, True]).head(top_n)
        if len(ranked) < min_names:
            continue
        ranked = ranked.copy()
        ranked["score"] = -ranked["turnover_ma"]
        chosen.append(ranked)
    if not chosen:
        return pd.DataFrame(), pd.DataFrame()
    selected = pd.concat(chosen, ignore_index=True)
    return emit_signals(
        selected,
        strategy_id=STRATEGY_ID,
        version=STRATEGY_VERSION,
        hold_days=HOLD_DAYS,
        signal_type="window",
        source_artifact=STRATEGY_ID,
        defect_tags="static_st,source_small_and_value_legs_omitted,external_unverified",
        beta_tag="csi300",
        alpha_tag="low_turnover_liquid",
        provider=data_provider,
        datasets=["stock_daily", "daily_basic", "universe_csi300_pit", "stock_basic"],
    )
