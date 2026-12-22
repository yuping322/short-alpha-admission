"""Pure signal formulas for the event and convertible candidates.

Network history for cancellation purpose, analyst ``ann_date``, and convertible
premium is not assumed to exist. These functions are the admission definitions
the research scripts apply once a PIT table is on disk.
"""

from __future__ import annotations

import pandas as pd


def double_low(price: pd.Series, conversion_value: pd.Series) -> pd.Series:
    """Standard double-low: price plus conversion premium expressed in points."""
    denom = pd.to_numeric(conversion_value, errors="coerce").replace(0.0, float("nan"))
    premium = (pd.to_numeric(price, errors="coerce") - denom) / denom
    return pd.to_numeric(price, errors="coerce") + premium * 100


def insider_clusters(
    events: pd.DataFrame,
    *,
    window_days: int = 20,
    min_people: int = 2,
    min_amount: float = 10_000_000,
    cooldown_days: int = 20,
) -> pd.DataFrame:
    """First day a trailing window of secondary-market buys clears size and headcount."""
    required = {"stock_code", "trade_date", "person", "amount"}
    missing = required.difference(events.columns)
    if missing:
        raise ValueError(f"insider events missing {sorted(missing)}")
    frame = events.dropna(subset=["stock_code", "trade_date", "person"]).copy()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    frame["amount"] = pd.to_numeric(frame["amount"], errors="coerce").fillna(0.0)
    frame = frame.loc[frame["amount"].gt(0)]
    rows = []
    for code, group in frame.groupby("stock_code", sort=False):
        group = group.sort_values("trade_date")
        last = None
        for day in group["trade_date"].drop_duplicates():
            window = group.loc[group["trade_date"].between(day - pd.Timedelta(days=window_days), day)]
            people = int(window["person"].nunique())
            amount = float(window["amount"].sum())
            if people < min_people or amount < min_amount:
                continue
            if last is not None and day <= last + pd.Timedelta(days=cooldown_days):
                continue
            rows.append((code, day, people, amount))
            last = day
    return pd.DataFrame(rows, columns=["stock_code", "trade_date", "people", "amount"])


def _need(frame: pd.DataFrame, columns: set[str], label: str) -> pd.DataFrame:
    missing = columns.difference(frame.columns)
    if missing:
        raise ValueError(f"{label} missing PIT columns {sorted(missing)}")
    return frame.copy()


def slow_bleed_first_yang(
    bars: pd.DataFrame,
    *,
    min_drop: float = 0.08,
    vol_shrink: float = 0.70,
    vol_surge: float = 1.50,
    min_yang_ret: float = 0.03,
    max_yang_ret: float = 0.095,
    ma_window: int = 10,
) -> pd.DataFrame:
    """阴跌缩量后的放量首阳。排除涨停封死，要求前置跌幅、缩量冰点、放量收复均线。"""
    frame = _need(bars, {"stock_code", "trade_date", "open", "close", "volume"}, "slow bleed")
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    for column in ("open", "close", "volume"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    rows = []
    for code, group in frame.dropna().groupby("stock_code", sort=False):
        group = group.sort_values("trade_date")
        close = group["close"]
        ret1 = close.pct_change(1, fill_method=None)
        prior_drop = close.shift(1) / close.shift(11) - 1.0
        volume = group["volume"]
        prior_volume = volume.shift(1).rolling(5, min_periods=5).mean()
        base_volume = volume.shift(6).rolling(20, min_periods=20).mean()
        ma = close.rolling(ma_window, min_periods=ma_window).mean()
        shrunk = prior_volume.le(base_volume * vol_shrink)
        yang = (
            close.gt(group["open"])
            & ret1.ge(min_yang_ret)
            & ret1.lt(max_yang_ret)
            & volume.ge(prior_volume * vol_surge)
            & close.gt(ma)
        )
        hit = prior_drop.le(-min_drop) & shrunk & yang
        for day in group.loc[hit.fillna(False), "trade_date"]:
            rows.append((code, day))
    return pd.DataFrame(rows, columns=["stock_code", "trade_date"])


def margin_liquidation_rebound(bars: pd.DataFrame) -> pd.DataFrame:
    """两融余额 5 日下降至少 8%（严格滞后 1 个交易日对齐 T+1 盘前披露），且收盘脱离 20 日低点。"""
    frame = _need(bars, {"stock_code", "trade_date", "close", "margin_balance"}, "margin rebound")
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    frame["close"] = pd.to_numeric(frame["close"], errors="coerce")
    frame["margin_balance"] = pd.to_numeric(frame["margin_balance"], errors="coerce")
    rows = []
    for code, group in frame.dropna().groupby("stock_code", sort=False):
        group = group.sort_values("trade_date")
        # Exchange margin data for day T is published pre-open on T+1, so at T close only T-1 is known.
        known_margin = group["margin_balance"].shift(1)
        forced = known_margin / known_margin.shift(5) - 1.0
        low = group["close"].rolling(20, min_periods=20).min()
        rebound = group["close"] / low - 1.0
        up = group["close"].gt(group["close"].shift(1))
        hit = forced.le(-0.08) & rebound.ge(0.03) & up
        for day in group.loc[hit.fillna(False), "trade_date"]:
            rows.append((code, day))
    return pd.DataFrame(rows, columns=["stock_code", "trade_date"])


def cancellation_buybacks(events: pd.DataFrame, *, min_amount: float = 50_000_000) -> pd.DataFrame:
    """注销式回购。没有公告日就不产生信号。"""
    frame = _need(events, {"stock_code", "ann_date", "purpose", "amount"}, "buyback")
    frame["ann_date"] = pd.to_datetime(frame["ann_date"])
    frame["amount"] = pd.to_numeric(frame["amount"], errors="coerce")
    purpose = frame["purpose"].astype(str)
    keep = purpose.str.contains("注销") & frame["amount"].ge(min_amount)
    out = frame.loc[keep, ["stock_code", "ann_date", "amount"]].dropna()
    return out.drop_duplicates(["stock_code", "ann_date"])


def distress_first_profit(reports: pd.DataFrame) -> pd.DataFrame:
    """连续两期亏损后的第一份盈利报告。按同报告期首次公告去重并要求公告日单调推进。"""
    frame = _need(reports, {"stock_code", "ann_date", "period", "net_profit"}, "distress profit")
    frame["ann_date"] = pd.to_datetime(frame["ann_date"])
    frame["period"] = pd.to_datetime(frame["period"])
    frame["net_profit"] = pd.to_numeric(frame["net_profit"], errors="coerce")
    rows = []
    for code, group in frame.dropna().groupby("stock_code", sort=False):
        first_seen = (
            group.sort_values(["ann_date", "period"])
            .drop_duplicates(["period"], keep="first")
            .sort_values("period")
        )
        profit = first_seen["net_profit"]
        causal = (
            first_seen["ann_date"].ge(first_seen["ann_date"].shift(1))
            & first_seen["ann_date"].shift(1).ge(first_seen["ann_date"].shift(2))
        )
        first = profit.gt(0) & profit.shift(1).lt(0) & profit.shift(2).lt(0) & causal
        for _, row in first_seen.loc[first.fillna(False)].iterrows():
            rows.append((code, row["ann_date"], row["period"], float(row["net_profit"])))
    return pd.DataFrame(rows, columns=["stock_code", "ann_date", "period", "net_profit"])


def holder_count_decline(
    panel: pd.DataFrame, *, min_mv: float = 10_000_000_000, drop: float = 0.10,
) -> pd.DataFrame:
    """中大盘股东户数较上一份已公告快照下降。"""
    frame = _need(panel, {"stock_code", "ann_date", "holder_num", "total_mv"}, "holder count")
    frame["ann_date"] = pd.to_datetime(frame["ann_date"])
    frame["holder_num"] = pd.to_numeric(frame["holder_num"], errors="coerce")
    frame["total_mv"] = pd.to_numeric(frame["total_mv"], errors="coerce")
    rows = []
    for code, group in frame.dropna().groupby("stock_code", sort=False):
        group = group.sort_values("ann_date")
        previous = group["holder_num"].shift(1)
        hit = group["total_mv"].ge(min_mv) & group["holder_num"].le(previous * (1.0 - drop))
        for _, row in group.loc[hit.fillna(False)].iterrows():
            rows.append((code, row["ann_date"], float(row["holder_num"]), float(row["total_mv"])))
    return pd.DataFrame(rows, columns=["stock_code", "ann_date", "holder_num", "total_mv"])


def analyst_revision_acceleration(revisions: pd.DataFrame) -> pd.DataFrame:
    """一致预期上调，且这次上调幅度大于上一次。只认公告日。"""
    frame = _need(revisions, {"stock_code", "ann_date", "eps"}, "analyst revision")
    frame["ann_date"] = pd.to_datetime(frame["ann_date"])
    frame["eps"] = pd.to_numeric(frame["eps"], errors="coerce")
    rows = []
    for code, group in frame.dropna().groupby("stock_code", sort=False):
        group = group.sort_values("ann_date")
        delta = group["eps"].diff()
        hit = delta.gt(0) & delta.shift(1).gt(0) & delta.gt(delta.shift(1))
        for _, row in group.loc[hit.fillna(False)].iterrows():
            rows.append((code, row["ann_date"], float(row["eps"])))
    return pd.DataFrame(rows, columns=["stock_code", "ann_date", "eps"])


UNBACKTESTED = (
    {
        "strategy_id": "sniper_margin_liquidation_rebound_v1",
        "blocker": "没有带公告时点的两融余额日频 PIT，公式在 margin_liquidation_rebound，没有回测。",
    },
    {
        "strategy_id": "sniper_slow_bleed_first_yang_v1",
        "blocker": "没有接到 replay_event_snipers 的整手成交，公式在 slow_bleed_first_yang，没有回测。",
    },
    {
        "strategy_id": "event_cancellation_buyback_v1",
        "blocker": "没有回购目的和公告日的历史 PIT，公式在 cancellation_buybacks，没有回测。",
    },
    {
        "strategy_id": "event_distress_first_profit_v1",
        "blocker": "没有带公告日的连续报告期净利润，公式在 distress_first_profit，没有回测。",
    },
    {
        "strategy_id": "slow_holder_count_v1",
        "blocker": "没有股东户数公告日和当时总市值，公式在 holder_count_decline，没有回测。",
    },
    {
        "strategy_id": "cb_double_low_rotation_v1",
        "blocker": "没有历史时点的转股价和转股价值，double_low 不能回填当前溢价。",
    },
    {
        "strategy_id": "slow_analyst_rev_uncrowded_v1",
        "blocker": "没有带公告日的一致预期 EPS 序列，analyst_revision_acceleration 没有回测。",
    },
    {
        "strategy_id": "event_insider_cluster_value_v1",
        "blocker": "公开增持没有独立公告时间，也没有进入 replay_event_snipers，Gate 1 不通过。",
    },
)
