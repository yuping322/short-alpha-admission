"""Build a calendar-anchored, card-driven comparison without registering it."""

from __future__ import annotations

from pathlib import Path
import pandas as pd
import yaml

from short_alpha_admission.plugins.registry import resolve_registry

from .reports import STEPS
from .evidence import TREND


def build_candidate(root: Path, sid, provider, calendar, through, *, single_tranche=False):
    """Rebuild from the same anchor, including the full buffered selection history."""
    if sid not in STEPS:
        raise ValueError("no reviewed schedule for strategy")
    if single_tranche and (not calendar.strict_replay or sid != "l3a_div_roe_trend_buf_v1"):
        raise ValueError("single-tranche comparison only applies to strict L3a replay")
    calendar.index(through)
    if pd.Timestamp(through) < calendar.anchor:
        raise ValueError("end precedes anchor")
    (spec,) = resolve_registry(root, [sid])
    card = yaml.safe_load(spec.card_path.read_text(encoding="utf-8"))
    params = dict(card["parameters"])
    if (
        card["strategy_id"] != sid
        or params.get("hold_days", spec.hold_days) != spec.hold_days
    ):
        raise ValueError("strategy card mismatch")
    step = STEPS[sid]
    if sid == "l3a_div_roe_trend_buf_v1":
        if (
            params["n_tranches"] * params["rebal_step"] != spec.hold_days
            or params["rebal_step"] != step
        ):
            raise ValueError("inconsistent tranche rotation")
        if single_tranche:
            step = spec.hold_days
            params.update(n_tranches=1, rebal_step=step)
    elif sid == TREND:
        if params.get("pool") != "zz800" or step != params.pop("hold_days"):
            raise ValueError("unexpected trend universe or interval")
        params["rebalance_sessions"] = step
    elif sid.startswith("spear_"):
        # The factor recipes are compiled into the individual builders.
        params = {
            k: v
            for k, v in params.items()
            if k
            in {
                "pool",
                "top_n",
                "hold_days",
                "max_industry_weight",
                "min_avg_amount_20d",
            }
        }
    else:
        params.pop("weighting_mode", None)
        params.pop("hold_days", None)
        params["rebalance_step"] = step
    signals, details = spec.builder(
        root,
        str(calendar.anchor.date()),
        str(pd.Timestamp(through).date()),
        data_provider=provider,
        review_calendar=calendar,
        **params,
    )
    if not signals.empty:
        if (
            not calendar.mask(signals.signal_date, step).all()
            or not signals.strategy_id.eq(sid).all()
        ):
            raise ValueError("candidate emitted off-calendar or wrong strategy")
    return signals, details, params
