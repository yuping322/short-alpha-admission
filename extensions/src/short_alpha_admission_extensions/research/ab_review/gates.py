"""Independent clock, identity and settlement checks for offline comparisons."""

from __future__ import annotations

from dataclasses import replace
from datetime import time
from hashlib import sha256
import json
import math
import re

import pandas as pd
from ..paper_review.evidence import TZ, local
from ..paper_review.replay import contract


def digest(path):
    h = sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def earliest(stamps, delay_seconds):
    if not math.isfinite(delay_seconds) or delay_seconds < 0:
        raise ValueError("negative or invalid submission delay")
    if len(stamps) != 4 or any(pd.isna(s) for s in stamps):
        return None
    return max(map(local, stamps)) + pd.Timedelta(seconds=delay_seconds)


def order_window(
    ready, date, model, *, auction=time(9, 25), internal=time(9, 30), minutes=None
):
    """Use exchange-local open days from the caller's verified calendar."""
    if ready is None or pd.isna(ready):
        return "missing_time", None
    ready = local(ready)
    day = pd.Timestamp(date).date()

    def at(t):
        return pd.Timestamp.combine(day, t).tz_localize(TZ)

    if model in ("next_open", "next_vwap"):
        cutoff = min(internal, auction if model == "next_open" else time(9, 30))
        return ("timely_model" if ready < at(cutoff) else "late"), at(cutoff)
    if model != "minute":
        raise ValueError("unknown order clock")
    if minutes is None:
        return "missing_minutes", None
    valid = sorted(local(t) for t in minutes)
    first = next(
        (
            t
            for t in valid
            if t >= ready.ceil("min")
            and t == t.floor("min")
            and (
                at(time(9, 30)) <= t < at(time(11, 30))
                or at(time(13)) <= t < at(time(15))
            )
        ),
        None,
    )
    return ("minute_available" if first is not None else "no_later_minute"), first


def check_plan(s, model, active, delay_seconds=0, internal=time(9, 30)):
    """Single timing and identity contract for the pilot and all-account review."""
    orders = s.orders
    if orders.empty:
        return "no_buy", None, None
    submit = earliest(
        [s.latest("known_at"), s.latest("decision_at"), s.created, s.visible],
        delay_seconds,
    )
    verdict, cutoff = order_window(submit, s.planned, model, internal=internal)
    if cutoff is None:
        cutoff = order_window(s.created, s.planned, model, internal=internal)[1]
    if not set(orders.strategy_id) <= set(active):
        raise ValueError("order outside frozen budget")
    versions = orders.strategy_id.map({k: r["version"] for k, r in active.items()})
    if (
        orders[["strategy_version", "entry_model", "signal_date"]].isna().any().any()
        or not versions.eq(orders.strategy_version).all()
        or not orders.entry_model.eq(model).all()
        or not pd.to_datetime(orders.signal_date).eq(s.day).all()
    ):
        raise ValueError("order does not match the frozen contract")
    hashes = [
        (s.meta.get("data_snapshot") or {}).get("snapshot_sha256"),
        s.meta.get("config_sha256"),
        s.meta.get("data_release_id"),
    ]
    if not all(
        re.fullmatch(r"[0-9a-f]{64}", v or "") for v in hashes
    ) or not re.fullmatch(r"[0-9a-f]{40}", s.meta.get("code_revision") or ""):
        reason = "incomplete_identity"
    elif submit is None or s.scope != "full":
        reason = "unverified"
    else:
        reason = "timing_only" if verdict == "timely_model" else "late"
    return reason, submit, cutoff


def gated(sessions, delay_seconds=0, internal=time(9, 30)):
    """Only filter new entries. The account planner still processes due exits."""
    rows, plans = [], []
    for s in sessions:
        info = s.evidence()
        model = contract(s.meta)[0].entry_model
        allocations = [
            r
            for r in s.meta["resolved_config"]["allocations"]
            if r["enabled"] and r["allocation"] > 0
        ]
        active = {r["strategy_id"]: r for r in allocations}
        if len(active) != len(allocations):
            raise ValueError("duplicate allocation")
        verdict, ready, cutoff = check_plan(s, model, active, delay_seconds, internal)
        if not s.orders.empty and not (
            s.scope == "full"
            and re.fullmatch(
                r"sha256:[0-9a-f]{64}", str(info.get("artifact_sha256", ""))
            )
        ):
            verdict = "missing_full_artifact"
        if verdict == "timing_only" and not s.orders.empty:
            accepted = s.orders
        else:
            accepted = s.orders.iloc[:0]
        plans.append(replace(s, orders=accepted.copy()))
        rows.append(
            dict(
                **info,
                model=model,
                submit_after=ready,
                cutoff=cutoff,
                clock_result=verdict,
                kept=len(accepted),
                skipped=len(s.orders) - len(accepted),
                forward_clock_only=verdict == "timing_only"
                and info.get("timing_gate") == "timing_only",
            )
        )
    return plans, rows


def omit(sessions, ids):
    return [
        replace(s, orders=s.orders[~s.orders.strategy_id.isin(ids)].copy())
        if not s.orders.empty
        else s
        for s in sessions
    ]


def reconcile_path(result, opening):
    """Independently balance every cash movement and end-of-day mark."""
    rows = []
    for d in result["paths"]:
        day = d["trade_date"]
        trades = [t for t in result["trades"] if t["trade_date"] == day]
        positions = [p for p in result["positions"] if p["trade_date"] == day]
        fees = sum(t["fee_cny"] for t in trades)
        delta = sum(
            (1 if t["action"] == "SELL" else -1) * t["filled_notional"] for t in trades
        )
        if any(
            t["action"] not in ("BUY", "SELL")
            or t["filled_notional"] < 0
            or t["fee_cny"] < 0
            for t in trades
        ):
            raise ValueError("invalid fill")
        if any(p["shares"] <= 0 or p["mark_price"] <= 0 for p in positions):
            raise ValueError("invalid lot")
        marks = sum(p["shares"] * p["mark_price"] for p in positions)
        # Corporate-action credits are separately attributed by the account engine.
        implied = d["cash_cny"] - opening - delta + fees
        difference = d["equity_cny"] - d["cash_cny"] - marks
        if not all(
            math.isfinite(v) and abs(v) < 0.01
            for v in (difference, fees - d["fees_cny"])
        ):
            raise ValueError("unbalanced marks or fees")
        if d["cash_cny"] < -0.01 or not math.isfinite(implied):
            raise ValueError("invalid account cash")
        rows.append(
            dict(
                book=d["book"],
                trade_date=day,
                external_delta=delta,
                fees=fees,
                unexplained_cash=implied,
                mark_error=difference,
                balanced=abs(implied) < 0.01,
                pending_exit=sum(bool(p["exit_due"]) for p in positions),
            )
        )
        opening = d["cash_cny"]
    return rows


def fingerprint(meta):
    return sha256(
        json.dumps(meta, sort_keys=True, allow_nan=False, default=str).encode()
    ).hexdigest()
