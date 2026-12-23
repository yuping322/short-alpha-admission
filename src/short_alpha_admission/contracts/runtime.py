from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass


@dataclass(frozen=True)
class RuntimeSpec:
    """Immutable single-source-of-truth for one strategy run."""

    strategy_id: str
    strategy_version: str
    card_sha256: str
    allocation: float
    role: str
    hold_days: int
    entry_model: str
    allowed_entry_models: frozenset[str]
    max_portfolio_weight: float | None
    max_single_name_weight: float | None
    max_industry_weight: float | None
    risk_budget_hash: str  # SHA256 of serialized risk_budget block


def build_runtime_spec(
    card: object,
    config_allocation: float,
    sleeve_mode: str = "portfolio",
) -> RuntimeSpec:
    """Build a runtime spec from immutable strategy metadata and run config.

    Portfolio allocation is configuration-owned. Registry defaults are only
    discovery metadata and must not override a fixed paper roster.
    """
    # Extract fields from card
    sid = getattr(card, "strategy_id", "")
    ver = getattr(card, "version", "")
    sha256 = getattr(card, "sha256", "")
    hold_days = getattr(card, "hold_days", 0)
    entry_model = getattr(card, "entry_model", "")
    allowed = getattr(card, "allowed_entry_models", frozenset([entry_model] if entry_model else []))
    if isinstance(allowed, (list, tuple, set, frozenset)):
        allowed = frozenset(allowed)
    else:
        allowed = frozenset([entry_model] if entry_model else [])

    # Risk budget from card.raw or card
    raw = getattr(card, "raw", {}) if not isinstance(card, dict) else card
    risk_budget = raw.get("risk_budget", {}) if isinstance(raw, dict) else {}
    max_portfolio_weight = risk_budget.get("max_portfolio_weight")
    max_single_name_weight = risk_budget.get("max_single_name_weight")
    max_industry_weight = risk_budget.get("max_industry_weight")

    # Config allocation is the only runtime source of truth.
    if not math.isfinite(config_allocation) or config_allocation < 0:
        raise ValueError(
            f"allocation must be finite and non-negative: config_allocation={config_allocation} for {sid}"
        )

    # Validate hold_days consistency
    card_hold_days = hold_days
    if card_hold_days > 0 and "hold_days" in raw:
        raw_hold_days = raw.get("hold_days", card_hold_days)
        if isinstance(raw_hold_days, (int, float)) and int(raw_hold_days) != card_hold_days:
            raise ValueError(f"hold_days mismatch: card.{hold_days} != raw.{raw_hold_days} for {sid}")

    # Validate entry_model
    if entry_model and entry_model not in allowed:
        raise ValueError(f"entry_model {entry_model} not in allowed {allowed} for {sid}")

    # Compute risk_budget_hash from serialized risk_budget block
    rb_serialized = json.dumps(risk_budget, sort_keys=True, default=str, allow_nan=False)
    risk_budget_hash = hashlib.sha256(rb_serialized.encode()).hexdigest()

    card_role = getattr(card, "role", None)
    if not card_role and isinstance(raw, dict):
        card_role = raw.get("role") or raw.get("admission", {}).get("requested_role")

    return RuntimeSpec(
        strategy_id=str(sid),
        strategy_version=str(ver),
        card_sha256=str(sha256),
        allocation=float(config_allocation),
        role=str(card_role or "unknown"),
        hold_days=int(hold_days),
        entry_model=str(entry_model),
        allowed_entry_models=allowed,
        max_portfolio_weight=float(max_portfolio_weight) if max_portfolio_weight is not None else None,
        max_single_name_weight=float(max_single_name_weight) if max_single_name_weight is not None else None,
        max_industry_weight=float(max_industry_weight) if max_industry_weight is not None else None,
        risk_budget_hash=risk_budget_hash,
    )


def validate_runtime_spec(spec: RuntimeSpec, sleeve_mode: str = "portfolio") -> None:
    """Validate RuntimeSpec requirements for portfolio mode."""
    if spec.max_portfolio_weight is None and sleeve_mode == "portfolio":
        raise ValueError(f"max_portfolio_weight is required in portfolio mode for {spec.strategy_id}")
    if not spec.allowed_entry_models and sleeve_mode == "portfolio":
        raise ValueError(f"allowed_entry_models must not be empty for {spec.strategy_id}")
    supported_entries = {"next_open", "next_vwap", "next_close"}
    invalid_entries = set(spec.allowed_entry_models) - supported_entries
    if invalid_entries or spec.entry_model not in supported_entries:
        raise ValueError(f"unsupported entry model contract for {spec.strategy_id}")
    if spec.entry_model not in spec.allowed_entry_models:
        raise ValueError(f"entry_model is not allowed for {spec.strategy_id}")
    if spec.hold_days <= 0:
        raise ValueError(f"hold_days must be positive for {spec.strategy_id}: {spec.hold_days}")
    if spec.role not in {"Core", "Window", "Overlay"}:
        raise ValueError(f"unsupported strategy role for {spec.strategy_id}: {spec.role}")
    if not math.isfinite(spec.allocation) or spec.allocation < 0 or spec.allocation > 1:
        raise ValueError(f"allocation must be in [0, 1] for {spec.strategy_id}")
    for name in ("max_portfolio_weight", "max_single_name_weight", "max_industry_weight"):
        value = getattr(spec, name)
        if value is not None and (not math.isfinite(value) or value < 0 or value > 1):
            raise ValueError(f"{name} must be in [0, 1] for {spec.strategy_id}")
