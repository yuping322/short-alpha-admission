from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from short_alpha_admission.infrastructure.files import sha256_file

SUPPORTED_HANDOVER_SCHEMAS: frozenset[str] = frozenset({"builder_observation/1.0"})


@dataclass(frozen=True)
class StrategyCard:
    strategy_id: str
    version: str
    path: Path
    raw: dict[str, Any]
    sha256: str

    @property
    def role(self) -> str:
        return str(self.raw.get("admission", {}).get("requested_role", "None"))

    @property
    def hold_days(self) -> int:
        return int(self.raw.get("signal_definition", {}).get("hold_days", 0))

    @property
    def entry_model(self) -> str:
        return str(self.raw.get("execution", {}).get("entry_model", ""))

    @property
    def allowed_entry_models(self) -> set[str]:
        execution = self.raw.get("execution", {})
        return {self.entry_model, *map(str, execution.get("alternatives", []))}

    @property
    def max_portfolio_weight(self) -> float | None:
        value = self.raw.get("risk_budget", {}).get("max_portfolio_weight")
        return float(value) if value is not None else None

    @property
    def data_sources(self) -> list[dict[str, Any]]:
        return list(self.raw.get("data", {}).get("sources", []))


def resolve_observation_card(raw: dict[str, Any]) -> dict[str, Any]:
    """Resolve execution, role and data policies locally, preserving signed bytes."""
    handover_schema = raw.get("handover_schema")
    if handover_schema is None:
        return raw
    if not isinstance(handover_schema, str) or handover_schema not in SUPPORTED_HANDOVER_SCHEMAS:
        raise ValueError(f"Unsupported handover_schema: {handover_schema!r}")
    from short_alpha_admission.market_data.contracts import contract_for

    timing = raw["strategy_card"]["execution_timing"]
    model = {"t_close_to_t1_open": "next_open", "t_close_to_t1_vwap": "next_vwap"}.get(timing)
    if not model or raw["execution"]["entry_model"] != model:
        raise ValueError("Inconsistent observation execution model")
    sources = [
        {**item, "known_at": contract_for(item["logical_name"]).known_at_policy}
        for item in raw["data"]["sources"]
    ]
    return {**raw, "admission": {"requested_role": "Window"}, "data": {"sources": sources}}


def load_card(path: Path) -> StrategyCard:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"strategy card must be a YAML mapping: {path}")
    digest = sha256_file(path)
    if not raw.get("strategy_id") or not raw.get("version"):
        raise ValueError(f"strategy card identity is incomplete: {path}")
    raw = resolve_observation_card(raw)
    return StrategyCard(str(raw["strategy_id"]), str(raw["version"]), path, raw, digest)


def validate_card_against_runtime(card: StrategyCard, *, strategy_id: str, version: str,
                                  hold_days: int, entry_model: str, role: str,
                                  allocation: float | None = None) -> None:
    values = {
        "strategy_id": (card.strategy_id, strategy_id),
        "version": (card.version, version),
        "hold_days": (card.hold_days, hold_days),
        "entry_model": (card.entry_model, entry_model),
        "role": (card.role, role),
    }
    errors = [f"{key}: card={left!r}, runtime={right!r}" for key, (left, right) in values.items() if left != right]
    if allocation is not None and allocation > 0 and card.max_portfolio_weight is None:
        errors.append("card is missing risk_budget.max_portfolio_weight for active allocation")
    if allocation is not None and card.max_portfolio_weight is not None and allocation > card.max_portfolio_weight + 1e-9:
        errors.append(f"allocation {allocation:.6f} exceeds card max {card.max_portfolio_weight:.6f}")
    if errors:
        raise ValueError(f"strategy runtime/card mismatch for {card.strategy_id}: " + "; ".join(errors))
