from __future__ import annotations

"""One allocation contract shared by admission, activation, and paper books."""

from dataclasses import dataclass
from typing import Iterable, Mapping

import pandas as pd


@dataclass(frozen=True)
class AllocationDecision:
    strategy_id: str
    base_weight: float
    card_cap: float | None
    participation_role: str
    enabled: bool
    run_state: str | None = None
    weight_source: str = "profile_config"


def resolve_base_allocations(config, specs: Iterable, cards: Iterable, *, sleeve_mode: str | None = None) -> dict[str, AllocationDecision]:
    """Resolve configuration-owned base weights and validate every hard cap.

    Registry ``default_weight`` is deliberately not read here.  It remains
    discovery metadata only; a frozen profile is the runtime source of truth.
    """
    mode = sleeve_mode or config.sleeve_mode
    configured = {item.strategy_id: item for item in config.allocations}
    result: dict[str, AllocationDecision] = {}
    for spec, card in zip(specs, cards):
        item = configured.get(spec.strategy_id)
        if item is None:
            raise ValueError(f"strategy is not declared in profile config: {spec.strategy_id}")
        if item.version and item.version != spec.version:
            raise ValueError(
                f"config version mismatch for {spec.strategy_id}: {item.version} != {spec.version}"
            )
        base = 1.0 if mode == "standalone" else (item.allocation if item.participates_in_portfolio else 0.0)
        cap = card.max_portfolio_weight
        if cap is not None and base > cap + 1e-9:
            raise ValueError(f"allocation {base:.6f} exceeds card max {cap:.6f} for {spec.strategy_id}")
        result[spec.strategy_id] = AllocationDecision(
            strategy_id=spec.strategy_id,
            base_weight=float(base),
            card_cap=cap,
            participation_role=item.participation_role,
            enabled=bool(item.enabled),
            run_state=item.run_state,
        )
    if mode == "portfolio" and sum(item.base_weight for item in result.values()) > 1.000001:
        raise ValueError("active portfolio allocation exceeds one")
    return result


def allocation_ledger(
    base: Mapping[str, AllocationDecision],
    activation: pd.DataFrame | None = None,
    *,
    trade_date: str | None = None,
    apply_activation: bool = False,
) -> pd.DataFrame:
    """Produce auditable base and effective weights without redistributing cash."""
    multipliers: dict[str, float] = {}
    reasons: dict[str, str] = {}
    if activation is not None and not activation.empty:
        rows = activation
        if trade_date is not None and "trade_date" in rows:
            rows = rows[rows["trade_date"].astype(str).str[:10].eq(str(trade_date)[:10])]
        for row in rows.to_dict("records"):
            sid = str(row.get("strategy_id", ""))
            multipliers[sid] = float(row.get("weight_multiplier", 0.0))
            reasons[sid] = str(row.get("reason_codes", ""))
    records = []
    for sid, decision in base.items():
        multiplier = multipliers.get(sid, 1.0) if apply_activation else 1.0
        effective = decision.base_weight * multiplier
        if decision.card_cap is not None:
            effective = min(effective, decision.card_cap)
        records.append({
            "trade_date": trade_date,
            "strategy_id": sid,
            "base_weight": decision.base_weight,
            "activation_multiplier": multiplier,
            "effective_weight": effective,
            "card_cap": decision.card_cap,
            "participation_role": decision.participation_role,
            "run_state": decision.run_state,
            "enabled": decision.enabled,
            "weight_source": decision.weight_source,
            "reason_codes": reasons.get(sid, "activation_observed" if not apply_activation else ""),
        })
    frame = pd.DataFrame(records)
    if not frame.empty:
        frame["cash_weight"] = max(0.0, 1.0 - float(frame["effective_weight"].sum()))
    return frame
