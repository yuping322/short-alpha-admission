"""Cross-asset rotation and sparse ETF snipers.

Signals use adjusted prices. Execution is next-open, long-only, and fully invested
in the target snapshot or in cash. Existing ``etf_defense_*`` universes are untouched.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.optimize import brentq

CASH = "CASH"
DURATION_BUCKETS = {
    "y30": ("511090.SH", "511130.SH"),
    "y10": ("511010.SH", "511260.SH"),
    "y5": ("511020.SH",),
}
DURATION_CAPS = {"y30": 0.35, "y10": 0.50, "y5": 1.0}
DURATION_GROUPS = {code: bucket for bucket, members in DURATION_BUCKETS.items() for code in members}
RESERVES = ("511360.SH", "511880.SH")
MACRO_GROUPS = {
    "518880.SH": "gold",
    "159980.SZ": "commodity",
    "159985.SZ": "commodity",
    "159981.SZ": "commodity",
    "513100.SH": "overseas",
    "513500.SH": "overseas",
    "513520.SH": "overseas",
    "513030.SH": "overseas",
    "513690.SH": "overseas",
    "511010.SH": "bond",
    "511260.SH": "bond",
    "511090.SH": "bond",
    "511020.SH": "bond",
}
DISCOUNT_ETFS = ("510300.SH", "510500.SH", "512100.SH")
BASIS_ETFS = {"IC": "510500.SH", "IM": "512100.SH"}
OVERSEAS = tuple(code for code, group in MACRO_GROUPS.items() if group == "overseas")


@dataclass(frozen=True)
class CrossMarket:
    opens: pd.DataFrame
    closes: pd.DataFrame
    amount: pd.DataFrame
    premium: pd.DataFrame
    benchmarks: pd.DataFrame


def _dates(index: pd.DatetimeIndex, frequency: str) -> list[pd.Timestamp]:
    calendar = pd.DatetimeIndex(index).sort_values()
    if frequency == "weekly":
        chosen = calendar.to_series().groupby(calendar.to_period("W-FRI")).tail(1)
    elif frequency == "biweekly":
        chosen = calendar[9::10]
    elif frequency == "monthly":
        chosen = calendar.to_series().groupby(calendar.to_period("M")).tail(1)
    else:
        raise ValueError("frequency must be weekly, biweekly, or monthly")
    return list(pd.DatetimeIndex(chosen))


def apply_buffer(
    previous: pd.Series,
    proposed: pd.Series,
    band: float,
    reserve: str,
    *,
    code_caps: dict[str, float] | None = None,
    groups: dict[str, str] | None = None,
    group_caps: dict[str, float] | None = None,
) -> pd.Series:
    """Keep a risky weight inside the no-trade band, then enforce caps again.

    Freed weight after a cap goes to ``reserve`` or cash. It is not handed to
    another risky sleeve.
    """
    names = previous.index.union(proposed.index).union(pd.Index([reserve, CASH])).unique()
    prev = previous.reindex(names).fillna(0.0)
    proposed = proposed.reindex(names).fillna(0.0)
    if reserve != CASH:
        proposed.loc[CASH] = 0.0
    mixed = proposed.copy()
    risky = names.difference(pd.Index([reserve, CASH]))
    for name in risky:
        if abs(float(proposed[name]) - float(prev[name])) < band:
            mixed.loc[name] = prev[name]
    mixed = mixed.clip(lower=0.0)
    mixed.loc[reserve] = 0.0
    if reserve != CASH:
        mixed.loc[CASH] = 0.0
    if code_caps or group_caps:
        capped = _cap_weights(mixed.reindex(risky).fillna(0.0), code_caps or {}, groups or {}, group_caps or {})
        mixed = capped.reindex(names).fillna(0.0)
    risky_sum = float(mixed.reindex(risky).fillna(0.0).sum())
    if risky_sum > 1.0:
        mixed.loc[risky] = mixed.reindex(risky).fillna(0.0) * (1.0 / risky_sum)
        if code_caps or group_caps:
            capped = _cap_weights(mixed.reindex(risky).fillna(0.0), code_caps or {}, groups or {}, group_caps or {})
            mixed = capped.reindex(names).fillna(0.0)
        risky_sum = float(mixed.reindex(risky).fillna(0.0).sum())
    mixed.loc[reserve] = max(0.0, 1.0 - risky_sum)
    return mixed.loc[mixed.gt(1e-10)]


def _cap_weights(weights: pd.Series, code_caps: dict[str, float], groups: dict[str, str], group_caps: dict[str, float]) -> pd.Series:
    capped = weights.clip(lower=0.0).astype(float).copy()
    for _ in range(8):
        for code, limit in code_caps.items():
            if capped.get(code, 0.0) > limit:
                capped.loc[code] = limit
        for group, limit in group_caps.items():
            members = [code for code in capped.index if groups.get(code) == group]
            total = float(capped.reindex(members).sum())
            if members and total > limit:
                capped.loc[members] *= limit / total
    total = float(capped.sum())
    if total > 1.0:
        capped /= total
    return capped.loc[capped.gt(1e-10)]


def _reserve(amount: pd.Series, eligible: pd.Series) -> str:
    choices = [code for code in RESERVES if bool(eligible.get(code, False))]
    if not choices:
        return CASH
    return max(choices, key=lambda code: float(amount.get(code, 0.0)))


def _rows(signal: pd.Timestamp, effective: pd.Timestamp, weights: pd.Series) -> list[tuple]:
    weights = weights[weights.gt(1e-10)]
    if weights.empty:
        weights = pd.Series({CASH: 1.0})
    total = float(weights.sum())
    weights = weights / total
    return [(signal, effective, code, float(weight)) for code, weight in weights.items()]


def build_duration_rotation(
    market: CrossMarket,
    frequency: str,
    first: pd.Timestamp,
    last: pd.Timestamp,
    *,
    windows: tuple[int, int, int] = (20, 60, 120),
    ma_window: int = 60,
    vol_window: int = 60,
    min_history: int = 127,
    adv_min: float = 30_000_000,
    buffer: float = 0.05,
) -> pd.DataFrame:
    close = market.closes.sort_index()
    fast, mid, slow = windows
    momentum = sum(close.pct_change(window, fill_method=None) for window in windows) / 3
    ready = close.rolling(min_history).count().eq(min_history)
    trend = close.gt(close.rolling(ma_window).mean()) & close.pct_change(fast, fill_method=None).gt(0) & momentum.gt(0)
    vol = close.pct_change(fill_method=None).rolling(vol_window).std()
    adv = market.amount.rolling(20).mean()
    eligible = ready & adv.ge(adv_min) & vol.gt(1e-8)
    rows: list[tuple] = []
    previous = pd.Series({CASH: 1.0})
    calendar = close.index
    decisions = _dates(calendar, frequency)
    for signal in decisions:
        loc = calendar.get_loc(signal)
        if isinstance(loc, slice) or loc + 1 >= len(calendar):
            continue
        effective = calendar[loc + 1]
        if not first <= effective <= last:
            continue
        live = eligible.loc[signal]
        reserve = _reserve(adv.loc[signal], live)
        chosen = {}
        inverse = {}
        for bucket, members in DURATION_BUCKETS.items():
            pool = [code for code in members if bool(live.get(code, False)) and bool(trend.at[signal, code])]
            if not pool:
                continue
            code = max(pool, key=lambda name: float(adv.at[signal, name]))
            chosen[bucket] = code
            inverse[code] = 1.0 / float(vol.at[signal, code])
        if inverse:
            raw = pd.Series(inverse)
            raw = raw / raw.sum()
            weights = _cap_weights(raw, {}, {code: bucket for bucket, code in chosen.items()}, DURATION_CAPS)
        else:
            weights = pd.Series(dtype=float)
        weights = apply_buffer(
            previous, weights, buffer, reserve,
            groups=DURATION_GROUPS, group_caps=DURATION_CAPS,
        )
        previous = weights
        rows.extend(_rows(signal, effective, weights))
    return pd.DataFrame(rows, columns=["signal_date", "effective_date", "security_code", "target_weight"])


def build_macro_tsmom(
    market: CrossMarket,
    frequency: str,
    first: pd.Timestamp,
    last: pd.Timestamp,
    *,
    windows: tuple[int, int, int] = (21, 63, 126),
    vol_window: int = 60,
    min_history: int = 127,
    adv_min: float = 30_000_000,
    buffer: float = 0.05,
    premium_max: float = 0.03,
) -> pd.DataFrame:
    close = market.closes.sort_index()
    signs = [np.sign(close.pct_change(window, fill_method=None)) for window in windows]
    score = sum(signs) / len(signs)
    history = close.rolling(min_history).count().eq(min_history)
    for window in windows:
        history = history & close.pct_change(window, fill_method=None).notna()
    vol = close.pct_change(fill_method=None).rolling(vol_window).std()
    adv = market.amount.rolling(20).mean()
    premium_ok = pd.DataFrame(True, index=close.index, columns=close.columns)
    for code in OVERSEAS:
        if code in market.premium.columns:
            premium_ok[code] = market.premium[code].le(premium_max)
        else:
            premium_ok[code] = False
    eligible = history & adv.ge(adv_min) & vol.gt(1e-8) & premium_ok & score.gt(0)
    rows: list[tuple] = []
    previous = pd.Series({CASH: 1.0})
    calendar = close.index
    code_caps = {code: 0.15 if group == "commodity" else 0.25 if group == "gold" else 0.40
                 for code, group in MACRO_GROUPS.items()}
    for signal in _dates(calendar, frequency):
        loc = calendar.get_loc(signal)
        if isinstance(loc, slice) or loc + 1 >= len(calendar):
            continue
        effective = calendar[loc + 1]
        if not first <= effective <= last:
            continue
        live = eligible.loc[signal]
        reserve = _reserve(adv.loc[signal], history.loc[signal] & adv.loc[signal].ge(adv_min))
        names = [code for code in MACRO_GROUPS if code in close.columns and bool(live.get(code, False))]
        if names:
            raw = score.loc[signal, names] / vol.loc[signal, names]
            raw = raw.clip(lower=0.0)
            raw = raw / raw.sum()
            weights = _cap_weights(raw, code_caps, MACRO_GROUPS, {"overseas": 0.25})
        else:
            weights = pd.Series(dtype=float)
        weights = apply_buffer(
            previous, weights, buffer, reserve,
            code_caps=code_caps, groups=MACRO_GROUPS, group_caps={"overseas": 0.25},
        )
        previous = weights
        rows.extend(_rows(signal, effective, weights))
    return pd.DataFrame(rows, columns=["signal_date", "effective_date", "security_code", "target_weight"])


def build_discount_basis_sniper(
    market: CrossMarket,
    basis: pd.DataFrame,
    first: pd.Timestamp,
    last: pd.Timestamp,
    *,
    hold_days: int = 7,
    discount: float = -0.005,
    lookback: int = 120,
) -> pd.DataFrame:
    """Buy the widest ETF discount or a converging futures-basis extreme, then hold."""
    calendar = market.closes.index.sort_values()
    premium = market.premium.reindex(calendar)
    lagged = premium.shift(1)
    discount_cut = lagged.rolling(lookback, min_periods=lookback).quantile(0.10)
    discount_hit = premium.le(discount) & premium.le(discount_cut) & premium.ge(-0.20)
    annualized = basis.reindex(calendar).astype(float)
    basis_cut = annualized.shift(1).rolling(lookback, min_periods=lookback).quantile(0.90)
    basis_hit = annualized.gt(basis_cut) & annualized.lt(annualized.shift(1))
    held_until: dict[str, pd.Timestamp] = {}
    rows: list[tuple] = []
    current: dict[str, float] = {}
    previous_key: tuple | None = None
    for loc in range(len(calendar) - 1):
        signal = calendar[loc]
        effective = calendar[loc + 1]
        current = {code: weight for code, weight in current.items() if held_until.get(code, effective) > effective}
        if not current and first <= effective <= last:
            picks: list[str] = []
            columns = [code for code in DISCOUNT_ETFS if code in discount_hit.columns]
            ranked = premium.loc[signal, columns].where(discount_hit.loc[signal, columns]) if columns else pd.Series(dtype=float)
            if ranked.notna().any():
                picks.append(str(ranked.idxmin()))
            for leg, code in BASIS_ETFS.items():
                if leg not in basis_hit.columns:
                    continue
                flag = basis_hit.at[signal, leg]
                if pd.notna(flag) and bool(flag):
                    picks.append(code)
            picks = list(dict.fromkeys(picks))
            if picks:
                weight = 1.0 / len(picks)
                current = {code: weight for code in picks}
                exit_loc = loc + 1 + hold_days
                exit_at = calendar[exit_loc] if exit_loc < len(calendar) else calendar[-1] + pd.Timedelta(days=1)
                for code in picks:
                    held_until[code] = exit_at
        if not first <= effective <= last:
            continue
        weights = pd.Series(current, dtype=float)
        if weights.empty:
            weights = pd.Series({CASH: 1.0})
        else:
            cash = 1.0 - float(weights.sum())
            if cash > 1e-10:
                weights[CASH] = cash
        key = tuple(sorted((code, round(float(weight), 8)) for code, weight in weights.items()))
        if key == previous_key:
            continue
        previous_key = key
        rows.extend(_rows(signal, effective, weights))
    return pd.DataFrame(rows, columns=["signal_date", "effective_date", "security_code", "target_weight"])


def _blocked_weight_to_cash(
    target: pd.Series,
    value: pd.Series,
    open_price: pd.Series,
    nav_open: float,
) -> pd.Series:
    """A missing open cannot be bought or sold, and its target is not scaled onto other ETFs.

    An existing holding with no open stays where it is. A new target for that
    name is dropped. Any book that would then exceed 1 is reduced only on the
    names that can still trade. The residual is cash.
    """
    blocked = open_price.isna() & ((target.gt(0)) | value.gt(0))
    locked = pd.Series(0.0, index=target.index, dtype=float)
    if nav_open > 0:
        locked.loc[blocked] = value.loc[blocked].clip(lower=0.0) / float(nav_open)
    requested = target.where(~blocked, 0.0).clip(lower=0.0)
    room = max(0.0, 1.0 - float(locked.sum()))
    requested_sum = float(requested.sum())
    if requested_sum > room and requested_sum > 0:
        requested = requested * (room / requested_sum)
    return requested.add(locked, fill_value=0.0)


def simulate(
    market: CrossMarket,
    targets: pd.DataFrame,
    first: pd.Timestamp,
    last: pd.Timestamp,
    cost_bps: int,
    groups: dict[str, str] | None = None,
) -> pd.DataFrame:
    if not 0 <= cost_bps <= 100:
        raise ValueError("cost_bps outside supported range")
    sessions = market.closes.loc[first:last].index
    if sessions.empty:
        raise ValueError("no sessions in the backtest interval")
    codes = list(market.closes.columns)
    if (
        targets.duplicated(["effective_date", "security_code"]).any()
        or not targets["security_code"].isin([*codes, CASH]).all()
        or targets["target_weight"].lt(0).any()
        or not np.allclose(targets.groupby("effective_date")["target_weight"].sum(), 1, atol=1e-8)
    ):
        raise ValueError("targets must be complete unique long-only snapshots")
    allocation = {
        day: rows.set_index("security_code")["target_weight"]
        for day, rows in targets.groupby("effective_date")
    }
    holdings = pd.Series(0.0, index=codes)
    cash, nav = 1.0, 1.0
    marks = market.closes.ffill()
    previous_close = marks.shift()
    rate = cost_bps / 10_000
    groups = groups or {}
    group_names = sorted(set(groups.values()))
    rows = []
    for day in sessions:
        open_price = market.opens.loc[day]
        value = holdings * open_price.div(previous_close.loc[day]).fillna(1.0)
        nav_open = cash + float(value.sum())
        turnover = fee = 0.0
        if day in allocation:
            target = allocation[day].reindex(codes, fill_value=0.0)
            tradable = target.gt(0) | value.gt(0)
            if (tradable & open_price.isna()).any():
                target = _blocked_weight_to_cash(target, value, open_price, nav_open)
            post_cost = brentq(
                lambda principal: principal + rate * (target * principal - value).abs().sum() - nav_open,
                nav_open * (1 - 2 * rate - 1e-12), nav_open,
                xtol=1e-14,
            )
            traded = (target * post_cost - value).abs()
            turnover = float(traded.sum() / nav_open) if nav_open else 0.0
            fee = nav_open - post_cost
            value = target * post_cost
            cash = post_cost - float(value.sum())
        growth = marks.loc[day].div(open_price)
        holdings = value * growth.fillna(1.0)
        nav_close = cash + float(holdings.sum())
        exposure = {name: 0.0 for name in group_names}
        if nav_close:
            for code, group in groups.items():
                if code in holdings.index:
                    exposure[group] += float(holdings[code]) / nav_close
        rows.append((day, nav_close, nav_close / nav - 1, fee / nav, turnover, cash / nav_close, *[exposure[name] for name in group_names]))
        nav = nav_close
    return pd.DataFrame(rows, columns=[
        "trade_date", "nav", "net_return", "cost_return", "gross_turnover", "cash_weight",
        *[f"weight_{name}" for name in group_names],
    ]).set_index("trade_date")
