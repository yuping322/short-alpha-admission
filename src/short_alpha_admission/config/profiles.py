from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Literal, Mapping



class ParameterProfile:
    """Frozen profile object recording a strategy's parameter set at approval time."""

    def __init__(
        self,
        profile_id: str,
        strategy_id: str,
        strategy_version: str,
        parameters: Mapping[str, Any],
        eligible_regimes: tuple[str, ...] = (),
        forbidden_regimes: tuple[str, ...] = (),
        evidence_run_id: str = "",
        approved_at: datetime | None = None,
        status: Literal["approved", "retired"] = "approved",
    ):
        self._profile_id = profile_id
        self._strategy_id = strategy_id
        self._strategy_version = strategy_version
        self._parameters = dict(parameters)
        self._eligible_regimes = tuple(eligible_regimes)
        self._forbidden_regimes = tuple(forbidden_regimes)
        self._evidence_run_id = evidence_run_id
        self._approved_at = approved_at or datetime.now(timezone.utc)
        self._status = status

    @property
    def profile_id(self) -> str:
        return self._profile_id

    @property
    def strategy_id(self) -> str:
        return self._strategy_id

    @property
    def strategy_version(self) -> str:
        return self._strategy_version

    @property
    def parameters(self) -> dict[str, Any]:
        return dict(self._parameters)

    @property
    def eligible_regimes(self) -> tuple[str, ...]:
        return self._eligible_regimes

    @property
    def forbidden_regimes(self) -> tuple[str, ...]:
        return self._forbidden_regimes

    @property
    def evidence_run_id(self) -> str:
        return self._evidence_run_id

    @property
    def approved_at(self) -> datetime:
        return self._approved_at

    @property
    def status(self) -> str:
        return self._status

    def parameter_hash(self) -> str:
        serialized = json.dumps(self._parameters, sort_keys=True, default=str, allow_nan=False)
        return hashlib.sha256(serialized.encode()).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile_id": self._profile_id,
            "strategy_id": self._strategy_id,
            "strategy_version": self._strategy_version,
            "parameters": self._parameters,
            "eligible_regimes": list(self._eligible_regimes),
            "forbidden_regimes": list(self._forbidden_regimes),
            "evidence_run_id": self._evidence_run_id,
            "approved_at": self._approved_at.isoformat(),
            "status": self._status,
            "parameter_hash": self.parameter_hash(),
        }


def build_default_profile(
    strategy_id: str,
    strategy_version: str,
    raw_card: dict,
) -> ParameterProfile:
    """Build default ParameterProfile from card-defined parameters (TopN, thresholds, gates)."""
    parameters: dict[str, Any] = {}
    signal_def = raw_card.get("signal_definition", {})
    parameters["top_n"] = signal_def.get("top_n")
    parameters["top_pct"] = signal_def.get("top_pct")
    parameters["entry_threshold"] = signal_def.get("entry_threshold")
    parameters["exit_threshold"] = signal_def.get("exit_threshold")
    parameters["gate_on_threshold"] = raw_card.get("gate", {}).get("on_threshold")
    parameters["gate_off_threshold"] = raw_card.get("gate", {}).get("off_threshold")
    risk_budget = raw_card.get("risk_budget", {})
    for k in ("max_portfolio_weight", "max_single_name_weight", "max_industry_weight"):
        if k in risk_budget:
            parameters[k] = risk_budget[k]
    parameters = {k: v for k, v in parameters.items() if v is not None}

    return ParameterProfile(
        profile_id=f"default_{strategy_id}_{strategy_version}",
        strategy_id=strategy_id,
        strategy_version=strategy_version,
        parameters=parameters,
        evidence_run_id="card_default",
        status="approved",
    )


def profile_hash(profile: ParameterProfile) -> str:
    """Return hash of the profile's full dictionary."""
    return hashlib.sha256(
        json.dumps(profile.to_dict(), sort_keys=True, default=str, allow_nan=False).encode()
    ).hexdigest()
