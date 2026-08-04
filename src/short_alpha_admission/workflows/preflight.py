"""Run-before-run admission checks.

This module deliberately contains only cheap, deterministic checks.  It does
not run a full strategy or produce a business decision; a strategy can still
be rejected by the post-run review stage.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

from short_alpha_admission.contracts.status import PreflightStatus


@dataclass(frozen=True)
class PreflightIssue:
    code: str
    message: str
    severity: str = "BLOCK"

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message, "severity": self.severity}


@dataclass(frozen=True)
class PreflightReport:
    request_id: str
    strategy_ids: tuple[str, ...]
    checked_at: str
    checks: Mapping[str, str]
    warnings: tuple[PreflightIssue, ...]
    blocking_reasons: tuple[PreflightIssue, ...]
    preflight_status: str

    @property
    def ready(self) -> bool:
        return self.preflight_status == PreflightStatus.READY.value

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "preflight_report/1.0",
            "request_id": self.request_id,
            "checked_at": self.checked_at,
            "strategy_ids": list(self.strategy_ids),
            "checks": dict(self.checks),
            "warnings": [item.to_dict() for item in self.warnings],
            "blocking_reasons": [item.to_dict() for item in self.blocking_reasons],
            "preflight_status": self.preflight_status,
        }


def _issue(code: str, message: str, *, severity: str = "BLOCK") -> PreflightIssue:
    return PreflightIssue(code=code, message=message, severity=severity)


def _screening_issues(screening: Mapping[str, Any] | None) -> tuple[list[PreflightIssue], list[PreflightIssue]]:
    if not screening:
        return [], []
    status = str(screening.get("status", "NOT_RUN")).upper()
    if status in {"PASS", "READY", "NOT_RUN", "SKIPPED"}:
        return [], []
    if status in {"WARN", "WARNING"}:
        return [], [_issue(
            "SCREENING_WARNING",
            str(screening.get("reason", "screening completed with a warning")),
            severity="WARN",
        )]
    return [_issue(
        "SCREENING_GATE_FAILED",
        str(screening.get("reason", "screening gate failed")),
    )], []


def evaluate_preflight(
    *,
    request_id: str,
    strategy_ids: Iterable[str],
    specs: Iterable[Any],
    cards: Iterable[Any],
    config: Any,
    snapshots: Iterable[Any] = (),
    screening: Mapping[str, Any] | None = None,
    checked_at: str,
) -> PreflightReport:
    """Evaluate the deterministic checks required before a formal Run.

    The function accepts duck-typed specs/cards/snapshots so the stable core
    does not depend on a concrete extension implementation.
    """
    selected = tuple(str(value) for value in strategy_ids)
    specs_list = list(specs)
    cards_list = list(cards)
    blocking: list[PreflightIssue] = []
    warnings: list[PreflightIssue] = []
    checks: dict[str, str] = {}

    if not selected:
        blocking.append(_issue("NO_STRATEGIES", "no strategy was selected for this request"))
        checks["strategy_selection"] = "BLOCK"
    elif len(selected) != len(set(selected)):
        blocking.append(_issue("DUPLICATE_STRATEGY_ID", "strategy IDs must be unique"))
        checks["strategy_selection"] = "BLOCK"
    else:
        checks["strategy_selection"] = "PASS"

    spec_ids = [str(getattr(spec, "strategy_id", "")) for spec in specs_list]
    if spec_ids != list(selected):
        blocking.append(_issue(
            "REGISTRY_SELECTION_MISMATCH",
            f"registry returned {spec_ids!r} for requested {list(selected)!r}",
        ))
        checks["registry"] = "BLOCK"
    else:
        checks["registry"] = "PASS"

    missing_cards = [
        str(getattr(card, "path", ""))
        for card in cards_list
        if not Path(getattr(card, "path", "")).is_file()
    ]
    if len(cards_list) != len(selected) or missing_cards:
        blocking.append(_issue(
            "CARD_MISSING",
            "strategy card count/path does not match the selected registry entries"
            + (f": {missing_cards!r}" if missing_cards else ""),
        ))
        checks["strategy_cards"] = "BLOCK"
    else:
        checks["strategy_cards"] = "PASS"

    config_ids = {str(getattr(item, "strategy_id", "")) for item in getattr(config, "allocations", ())}
    if config_ids and not set(selected).issubset(config_ids):
        missing = sorted(set(selected) - config_ids)
        blocking.append(_issue(
            "CONFIG_STRATEGY_MISSING",
            f"selected strategies are absent from the resolved profile: {missing}",
        ))
        checks["resolved_config"] = "BLOCK"
    else:
        checks["resolved_config"] = "PASS"

    snapshot_list = list(snapshots)
    blocked_sources = [
        str(getattr(item, "logical_name", "unknown"))
        for item in snapshot_list
        if str(getattr(item, "status", "")).upper() == "BLOCK"
    ]
    warned_sources = [
        str(getattr(item, "logical_name", "unknown"))
        for item in snapshot_list
        if str(getattr(item, "status", "")).upper() == "WARN"
    ]
    if blocked_sources:
        blocking.append(_issue(
            "DATA_BLOCKED",
            f"required data sources are blocked: {blocked_sources}",
        ))
        checks["data_snapshot"] = "BLOCK"
    else:
        checks["data_snapshot"] = "PASS"
    if warned_sources:
        warnings.append(_issue(
            "DATA_WARNING",
            f"data sources have warnings: {warned_sources}",
            severity="WARN",
        ))

    screening_blocking, screening_warnings = _screening_issues(screening)
    blocking.extend(screening_blocking)
    warnings.extend(screening_warnings)
    checks["screening"] = str((screening or {}).get("status", "NOT_RUN")).upper()

    return PreflightReport(
        request_id=str(request_id),
        strategy_ids=selected,
        checked_at=str(checked_at),
        checks=checks,
        warnings=tuple(warnings),
        blocking_reasons=tuple(blocking),
        preflight_status=(
            PreflightStatus.READY.value
            if not blocking else PreflightStatus.BLOCKED.value
        ),
    )


__all__ = ["PreflightIssue", "PreflightReport", "evaluate_preflight"]
