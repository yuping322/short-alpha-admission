"""Offline C2 replay. No account writes, live orders, or inferred auction fills.

Replay one isolated instance from cash on a complete ordered CN calendar.
Supply independently verified receipts for exact c2_decision.json bytes and
start-labelled continuous-trading minutes. The caller authenticates the
receipt source and calendar. No cash is shared with equity strategies.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import hashlib
import json
import math
import re
from typing import Sequence

import pandas as pd

from short_alpha_admission.infrastructure.dates import SHANGHAI_TZ as TZ
from short_alpha_admission_extensions.etf.overnight_c2 import (
    DEFAULT_DURATION_ETF, DEFAULT_SHORT_BOND_ETF, DEFAULT_TARGET_ETF,
    DEFAULT_MA_WINDOW, DEFAULT_MAX_OPEN_GAP, DEFAULT_MAX_US_STALE_DAYS,
)

PROFILES = {"live_ortho_hybrid_v0141", "live_ortho_hybrid_v0143"}
PARKS = {DEFAULT_DURATION_ETF, DEFAULT_SHORT_BOND_ETF}
ACTIONS = {
    "BUY_159915": {DEFAULT_TARGET_ETF},
    "SKIP_GAP_GUARD": PARKS,
    "PARK_511260": {DEFAULT_DURATION_ETF},
    "PARK_511360": {DEFAULT_SHORT_BOND_ETF},
}


@dataclass(frozen=True)
class Receipt:
    raw: bytes
    sha256: str
    source: str
    revision: str
    event: str
    visible_at: str


@dataclass(frozen=True)
class Minute:
    start: str
    etf: str
    vwap: float
    volume_shares: int
    can_buy: bool
    can_sell: bool


@dataclass(frozen=True)
class ShadowPolicy:
    profile: str
    instance_id: str
    revision: str
    capital_cny: float
    etf_name_cap: float
    fee_bps: float
    min_fee_cny: float
    slippage_bps: float
    latency_seconds: float
    participation: float = 0.05

    def __post_init__(self):
        if self.profile not in PROFILES or not self.instance_id.strip() or not re.fullmatch("[0-9a-f]{40}", self.revision):
            raise ValueError("Invalid C2 account or runtime")
        for v in (self.capital_cny, self.etf_name_cap, self.fee_bps, self.min_fee_cny,
                  self.slippage_bps, self.latency_seconds, self.participation):
            if not math.isfinite(v) or v < 0:
                raise ValueError("C2 requires nonnegative finite inputs")
        if (not self.capital_cny or self.etf_name_cap > 1 or not 0 < self.participation <= 0.05
                or max(self.fee_bps, self.slippage_bps) >= 10_000):
            raise ValueError("Invalid C2 budget, costs or participation")


def _time(value: str) -> datetime:
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("C2 requires offset-aware timestamps")
    return stamp.astimezone(TZ)


def _local(day: date, h: int, m: int) -> datetime:
    return datetime.combine(day, time(h, m), tzinfo=TZ)


def _check(
    policy: ShadowPolicy,
    receipt: Receipt,
    cn: dict[date, date],
    us: Sequence[date],
) -> tuple[date, datetime, str, str] | str:
    if not isinstance(receipt.source, str) or not receipt.source.strip() or hashlib.sha256(receipt.raw).hexdigest() != receipt.sha256:
        return "missing_or_changed_evidence"
    if receipt.revision != policy.revision or receipt.event != "schedule":
        return "wrong_runtime_or_manual"
    data = json.loads(receipt.raw)
    day = date.fromisoformat(data["trade_date"])
    if day not in cn or data.get("review_only") is not False:
        return "closed_or_review_only"
    checked, completed, visible = map(_time, (data["checked_at"], data["completed_at"], receipt.visible_at))
    if not _local(day, 9, 26) <= checked <= completed <= visible < _local(day, 9, 30):
        return "late_or_invalid_clock"
    if (not isinstance(data["profiles"], list) or policy.profile not in data["profiles"]
            or data["sleeve_allocation"] != 0.20 or data["target_etf"] not in ACTIONS.get(data["action"], set())):
        return "wrong_target_or_budget"
    panic = data["action"] in {"BUY_159915", "SKIP_GAP_GUARD"}
    if data.get("panic_triggered") is not panic:
        return "inconsistent_trigger"
    if panic:
        opening, close = data["etf_159915_open"], data["etf_159915_prev_close"]
        if any(not math.isfinite(px) or px <= 0 for px in (opening, close)):
            return "invalid_auction_pair"
        gap = opening / close - 1
        skip = gap > DEFAULT_MAX_OPEN_GAP and not math.isclose(gap, DEFAULT_MAX_OPEN_GAP, abs_tol=1e-15, rel_tol=0)
        if skip != (data["action"] == "SKIP_GAP_GUARD"):
            return "inconsistent_gap"
    reference = [d for d in us if d < day][-2:]
    if (len(reference) < 2 or (day - reference[-1]).days > DEFAULT_MAX_US_STALE_DAYS
            or data.get("us_signal_date") != reference[-1].isoformat()
            or data.get("us_base_date") != reference[0].isoformat()
            or data.get("bond_signal_date") != cn[day].isoformat()
            or data.get("bond_observations") != DEFAULT_MA_WINDOW):
        return "unverified_market_sessions"
    return day, visible, data["action"], data["target_etf"]


def _fill(
    bars: list[tuple[datetime, Minute]], etf: str, after: datetime, held: int, cash: float, policy: ShadowPolicy,
) -> dict | None:
    """One cash-notional order or a precommitted exit, no same-bar recycling."""
    buying = not held
    for start, bar in bars:
        if start < after or bar.etf != etf or (bar.can_buy if buying else bar.can_sell) is not True:
            continue
        capacity = int(bar.volume_shares * policy.participation) // 100 * 100
        if capacity == 0:
            continue
        px = bar.vwap * (1 + (1 if buying else -1) * policy.slippage_bps / 10_000)
        fee_rate = policy.fee_bps / 10_000
        if buying:
            budget = min(cash, policy.capital_cny * 0.20)
            net = min(budget / (1 + fee_rate), budget - policy.min_fee_cny)
            qty = min(capacity, int(net / px) // 100 * 100)
        else:
            qty = min(capacity, held)
        if qty <= 0:
            break
        fee = max(policy.min_fee_cny, qty * px * fee_rate)
        balance = cash + (-1 if buying else 1) * qty * px - fee
        if balance < -1e-8:
            break
        return {"minute_start": start, "price": px, "quantity": qty,
                "fee_cny": fee, "cash_cny": max(balance, 0.0)}
    return None


def replay_c2_shadow(
    policy: ShadowPolicy, receipts: Sequence[Receipt], minutes: Sequence[Minute], *,
    cn_sessions: Sequence[date], us_sessions: Sequence[date],
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return attempts and the deterministic simulated subledger.

    Supply the preceding Chinese session as the first calendar row (warmup
    only), and previous US session labels in New York local dates. The first
    timely, version-matched receipt wins. Replaying the same inputs does not
    append orders. Existing positions have a frozen next-session exit, unless
    rolling the same bond park. Missing exit evidence retains risk and cash.
    """
    if len(cn_sessions) < 2 or any(
        list(days) != sorted(set(days)) or any(d.weekday() >= 5 for d in days)
        for days in (cn_sessions, us_sessions)
    ):
        raise ValueError("Supply ordered, unique exchange sessions and one CN warmup day")
    prior = dict(zip(cn_sessions[1:], cn_sessions[:-1]))
    attempts, valid, orders = [], [], {}
    identity = dict(instance_id=policy.instance_id, profile=policy.profile, revision=policy.revision)
    for receipt in receipts:
        row = dict(identity, source=receipt.source, visible_at=receipt.visible_at, sha256=receipt.sha256)
        attempts.append(row)
        try:
            checked = _check(policy, receipt, prior, us_sessions)
        except (ValueError, KeyError, TypeError):
            checked = "invalid_receipt"
        if isinstance(checked, str):
            row["status"] = checked
        else:
            day, visible, action, etf = checked
            row.update(trade_date=day, action=action, etf=etf)
            valid.append((visible, receipt.sha256, receipt.source, row))
    for visible, digest, _, row in sorted(valid, key=lambda x: x[:3]):
        day = row["trade_date"]
        if day in orders:
            row["status"] = "duplicate" if orders[day][1] == digest else "superseded_attempt"
        else:
            orders[day] = (visible, digest, row["etf"])
            row["status"] = "selected"

    quotes: dict[date, list[tuple[datetime, Minute]]] = {day: [] for day in prior}
    seen = set()
    for bar in minutes:
        start = _time(bar.start)
        if start.date() not in prior or not (time(9, 30) <= start.time() < time(11, 30)
                                            or time(13) <= start.time() < time(14, 57)):
            continue
        if (bar.etf, start) in seen or start.second or start.microsecond:
            raise ValueError("Duplicate or non-minute C2 quote")
        seen.add((bar.etf, start))
        if (math.isfinite(bar.vwap) and bar.vwap > 0
                and math.isfinite(bar.volume_shares) and bar.volume_shares > 0):
            quotes[start.date()].append((start, bar))

    cash = policy.capital_cny * 0.20
    held, security, origin = 0, "", None
    ledger = []
    for day in prior:
        bars = sorted(quotes[day], key=lambda x: x[0])
        after = _local(day, 9, 30)
        _, digest, target = orders.get(day, (None, None, None))
        base = dict(identity, trade_date=day, decision_sha256=digest)
        if held and security == target and security in PARKS:
            ledger.append(dict(base, status="hold_park", etf=security, shares=held, cash_cny=cash))
            continue
        if held:
            sale = _fill(bars, security, after, held, cash, policy)
            if sale:
                cash, held = sale["cash_cny"], held - sale["quantity"]
                after = sale["minute_start"] + timedelta(minutes=1, seconds=policy.latency_seconds)
                ledger.append(dict(base, status="sell", etf=security, shares=held, origin_sha256=origin, **sale))
            if held:
                ledger.append(dict(base, status="exit_blocked", etf=security, shares=held,
                                   cash_cny=cash, origin_sha256=origin))
                continue
            if target is None:
                continue
        if target is None:
            status = "no_verified_decision"
        elif policy.etf_name_cap < 0.20:
            status = "name_cap_conflict"
        else:
            after = max(after, orders[day][0] + timedelta(seconds=policy.latency_seconds))
            buy = _fill(bars, target, after, 0, cash, policy)
            if buy:
                cash, held = buy["cash_cny"], buy["quantity"]
                security, origin = target, digest
                ledger.append(dict(base, status="buy", etf=security, shares=held, **buy))
                continue
            status = "no_executable_minute_or_lot"
        ledger.append(dict(base, status=status, etf=target, shares=held, cash_cny=cash))
    return pd.DataFrame(attempts), pd.DataFrame(ledger)
