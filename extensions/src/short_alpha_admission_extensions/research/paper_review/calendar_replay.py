"""Read-only, cold-start and restart checks for the anchored 42 and trend builders.

Call replay_calendar(root, sid, provider, calendar, through), retaining the third
return value as JSON. Pass it as previous=... on restart. Always use a complete
exchange calendar with prehistory and the original anchor. Rebuilding the
selection buffer from that anchor avoids trusting a detached saved roster.
No checkpoint is a record of fills, an execution approval or proof of data vintage.
"""

from __future__ import annotations

from dataclasses import replace
import hashlib
import json

import pandas as pd

from short_alpha_admission.contracts.signals import validate_signals
from short_alpha_admission.plugins.registry import resolve_registry

from .candidate import build_candidate
from .evidence import TREND
from .reports import STEPS

L3A = "l3a_div_roe_trend_buf_v1"
DIVIDEND = "zz1800_div_lowto_capwt_30d_v1"
WARMUP = {L3A: 119, DIVIDEND: 19, TREND: 125}


def _digest(value):
    encoded = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def replay_calendar(root, sid, provider, calendar, through, *, previous=None, single_tranche=False):
    """Return new signals, new session diagnostics, and a verified prefix checkpoint.

    single_tranche compares the L3a 1x30 and 3x10 schedules on the same
    input contract. It does not emulate the old cache-dependent selection.
    """
    if sid not in WARMUP:
        raise ValueError("unsupported calendar replay strategy")
    calendar = replace(calendar, strict_replay=True)
    through = pd.Timestamp(through)
    days = calendar.required_sessions(through, 0)
    history = calendar.required_sessions(through, WARMUP[sid])
    prior_day = pd.Timestamp(previous["through"]) if previous is not None else None
    if previous is not None and prior_day not in days:
        raise ValueError("checkpoint date outside replay")
    signals, _, params = build_candidate(
        root, sid, provider, calendar, through, single_tranche=single_tranche
    )
    count = params.get("n_tranches", 1)
    step = params.get("rebal_step", STEPS[sid])
    batches = {}
    if not signals.empty:
        validate_signals(signals)
        if not signals.tranche_divisor.eq(count).all() or not signals.hold_days.eq(count * step).all():
            raise ValueError("candidate holding period or tranche divisor mismatch")
        batches = {day: batch for day, batch in signals.groupby("signal_date")}
        if not set(batches).issubset(days):
            raise ValueError("signal date outside replay")
    (spec,) = resolve_registry(root, [sid])
    identity = {
        "schema": "calendar_replay/1.0",
        "strategy_id": sid,
        "card_sha256": hashlib.sha256(spec.card_path.read_bytes()).hexdigest(),
        "parameters": params,
        "anchor": str(calendar.anchor.date()),
        "warmup_start": str(history[0].date()),
        "initial_buffer": "empty",
        "parameters_sha256": _digest(params),
        "step": step,
        "n_tranches": count,
    }
    digest = _digest(identity)
    buffer = [[] for _ in range(count)]
    diagnostics = []
    for i, day in enumerate(days):
        timing = calendar.status(day, step)
        slot = (i // step) % count
        batch = batches.get(day)
        entries = []
        if batch is not None:
            # Bind the actual order of names as well as their normalized weights,
            # scores, timing and ranking. No end-of-run metadata enters the prefix.
            for r in batch.itertuples():
                entries.append([
                    r.stock_code, float(r.target_weight), float(r.score_raw), float(r.rank_pct),
                    str(r.known_at), str(r.decision_at), r.entry_model,
                ])
            buffer[slot] = [r[0] for r in entries]
        digest = _digest([digest, str(day.date()), entries])
        if day == prior_day or day == through:
            checkpoint = {
                **identity,
                "through": str(day.date()),
                "rotation_slot": slot,
                "calendar_sha256": _digest(history[history <= day].strftime("%Y-%m-%d").tolist()),
                "prefix_sha256": digest,
                "buffer": [list(names) for names in buffer],
            }
            if day == prior_day and previous != checkpoint:
                raise ValueError("calendar, parameters or selection changed before checkpoint")
        if prior_day is None or day > prior_day:
            diagnostics.append({
                **timing,
                "trade_date": day,
                "slot": slot if timing["due"] else None,
                "status": "selected" if entries else ("no_selection" if timing["due"] else "not_due"),
                "n_names": len(entries),
                "entry_fraction": sum(r[1] for r in entries) / count,
                "buffer_sha256": _digest(buffer),
            })
    if previous is not None and not signals.empty:
        signals = signals.loc[signals.signal_date > prior_day].reset_index(drop=True)
    return signals, pd.DataFrame(diagnostics), checkpoint
