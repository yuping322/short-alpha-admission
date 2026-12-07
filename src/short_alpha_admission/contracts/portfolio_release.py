from __future__ import annotations

"""Fail-closed consumer for Factor Portfolio Engine Portfolio Releases."""

from dataclasses import dataclass, replace
from datetime import date, datetime
import hashlib
import json
import math
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from short_alpha_admission.config.runtime import RunConfig, StrategyAllocation, validate_config
from short_alpha_admission.infrastructure.files import sha256_file


_ACCEPTED_STATUSES = {
    "OPTIMAL", "OPTIMAL_INACCURATE", "SOFT_RELAXED", "ANCHOR_FALLBACK", "CASH_FALLBACK",
}


@dataclass(frozen=True)
class PortfolioRelease:
    path: Path
    file_sha256: str
    portfolio_release_id: str
    decision_sha256: str
    policy_sha256: str
    status: str
    decision_level: str
    valid_from: str
    valid_until: str | None
    cash_weight: float
    allocations: tuple[dict[str, Any], ...]
    raw: dict[str, Any]


@dataclass(frozen=True)
class PortfolioApproval:
    path: Path
    file_sha256: str
    approved_by: str
    approved_at: str
    raw: dict[str, Any]


def build_strategy_budget_release(
    allocations: dict[str, float],
    *,
    valid_from: str,
    valid_until: str | None = None,
    versions: dict[str, str] | None = None,
    status: str = "OPTIMAL",
    policy_id: str = "forward_paper_budget_v1",
) -> dict[str, Any]:
    """Build a schema-valid ``portfolio_release/1.0`` STRATEGY_BUDGET payload.

    Enforces deterministic SHA-256 identity hashes, non-negative weights summing
    to <= 1.0 (with residual cash), and explicit ``selected`` agreement so the
    generated payload passes ``load_portfolio_release`` fail-closed validation.
    """
    if status not in _ACCEPTED_STATUSES:
        raise ValueError(f"unsupported release status: {status}")
    date.fromisoformat(str(valid_from)[:10])
    if valid_until is not None:
        date.fromisoformat(str(valid_until)[:10])

    ver_map = versions or {}
    rows: list[dict[str, Any]] = []
    total = 0.0
    for sid in sorted(allocations):
        weight = float(allocations[sid])
        if not math.isfinite(weight) or weight < 0.0:
            raise ValueError(f"invalid allocation for {sid}: {weight}")
        rounded = round(weight, 6)
        selected = rounded > 1e-9
        row: dict[str, Any] = {
            "strategy_id": str(sid),
            "allocation": rounded,
            "selected": selected,
            "reason": "SELECTED" if selected else "ZERO_WEIGHT",
        }
        if sid in ver_map and ver_map[sid] is not None:
            row["version"] = str(ver_map[sid])
        rows.append(row)
        total += row["allocation"]

    total = round(total, 6)
    if total > 1.0 + 1e-9:
        raise ValueError(f"total allocation exceeds 1.0: {total}")
    cash_weight = round(max(0.0, 1.0 - total), 6)

    policy_sha = hashlib.sha256(str(policy_id).encode("utf-8")).hexdigest()
    canonical = json.dumps(
        {
            "decision_level": "STRATEGY_BUDGET",
            "policy_sha256": policy_sha,
            "valid_from": str(valid_from)[:10],
            "valid_until": str(valid_until)[:10] if valid_until else None,
            "allocations": rows,
            "cash_weight": cash_weight,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    decision_sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    payload: dict[str, Any] = {
        "schema_version": "portfolio_release/1.0",
        "portfolio_release_id": f"pr-{decision_sha[:20]}",
        "decision_sha256": decision_sha,
        "policy_sha256": policy_sha,
        "decision_level": "STRATEGY_BUDGET",
        "status": status,
        "valid_from": str(valid_from)[:10],
        "cash_weight": cash_weight,
        "allocations": rows,
        "audit": {
            "status": "PASS",
            "hard_constraint_violations": [],
            "total_allocation": total,
        },
    }
    if valid_until is not None:
        payload["valid_until"] = str(valid_until)[:10]
    return payload


def build_portfolio_approval(
    release_path: Path, *, approved_by: str, approved_at: str | None = None,
) -> dict[str, Any]:
    """Build approval payload data; persistence belongs to the external approval flow."""
    release = load_portfolio_release(release_path)
    approver = str(approved_by).strip()
    if not approver:
        raise ValueError("approved_by is required")
    return {
        "schema_version": "portfolio_release_approval/1.0",
        "status": "APPROVED",
        "approved_for": "FORWARD_PAPER",
        "portfolio_release_id": release.portfolio_release_id,
        "decision_sha256": release.decision_sha256,
        "policy_sha256": release.policy_sha256,
        "portfolio_release_sha256": release.file_sha256,
        "approved_by": approver,
        "approved_at": approved_at or datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
        "broker_live_eligible": False,
    }


def load_portfolio_release(path: Path, *, as_of: str | None = None) -> PortfolioRelease:
    path = path.expanduser().resolve()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read Portfolio Release: {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("Portfolio Release payload must be a JSON object")
    if raw.get("schema_version") != "portfolio_release/1.0":
        raise ValueError("unsupported Portfolio Release schema")
    if raw.get("decision_level") != "STRATEGY_BUDGET":
        raise ValueError("SAA strategy execution requires a STRATEGY_BUDGET Portfolio Release")
    if raw.get("status") not in _ACCEPTED_STATUSES:
        raise ValueError(f"Portfolio Release is not executable: status={raw.get('status')}")
    audit = raw.get("audit") or {}
    if not isinstance(audit, dict) or audit.get("status") != "PASS" or audit.get("hard_constraint_violations"):
        raise ValueError("Portfolio Release post-solve audit is not PASS")
    release_id = str(raw.get("portfolio_release_id") or "")
    decision_sha = str(raw.get("decision_sha256") or "")
    policy_sha = str(raw.get("policy_sha256") or "")
    if release_id != f"pr-{decision_sha[:20]}" or len(decision_sha) != 64 or len(policy_sha) != 64:
        raise ValueError("Portfolio Release identity/hash fields are invalid")
    valid_from = str(raw.get("valid_from") or "")[:10]
    valid_until = str(raw.get("valid_until"))[:10] if raw.get("valid_until") else None
    try:
        date.fromisoformat(valid_from)
        if valid_until:
            date.fromisoformat(valid_until)
    except ValueError as exc:
        raise ValueError("Portfolio Release validity dates are invalid") from exc
    if as_of:
        current = date.fromisoformat(str(as_of)[:10])
        if current < date.fromisoformat(valid_from) or (valid_until and current > date.fromisoformat(valid_until)):
            raise ValueError(f"Portfolio Release is not valid on {current}")
    rows = raw.get("allocations")
    if not isinstance(rows, list):
        raise ValueError("Portfolio Release allocations must be a list")
    seen: set[str] = set()
    total = 0.0
    normalized: list[dict[str, Any]] = []
    for item in rows:
        if not isinstance(item, dict):
            raise ValueError("Portfolio Release allocation row must be an object")
        sid = str(item.get("strategy_id") or "")
        weight = float(item.get("allocation", float("nan")))
        if not sid or sid in seen or not math.isfinite(weight) or weight < 0:
            raise ValueError(f"invalid Portfolio Release allocation row: {sid or '<missing>'}")
        selected = bool(item.get("selected", False))
        if selected != (weight > 1e-9):
            raise ValueError(f"Portfolio Release selected flag disagrees with allocation: {sid}")
        seen.add(sid)
        total += weight
        normalized.append(dict(item))
    cash = float(raw.get("cash_weight", float("nan")))
    if not math.isfinite(cash) or cash < -1e-9 or abs(total + cash - 1.0) > 1e-6:
        raise ValueError("Portfolio Release allocations and cash must sum to one")
    if abs(float(audit.get("total_allocation", total)) - total) > 1e-6:
        raise ValueError("Portfolio Release audit total does not match allocations")
    return PortfolioRelease(
        path=path,
        file_sha256=sha256_file(path),
        portfolio_release_id=release_id,
        decision_sha256=decision_sha,
        policy_sha256=policy_sha,
        status=str(raw["status"]),
        decision_level=str(raw["decision_level"]),
        valid_from=valid_from,
        valid_until=valid_until,
        cash_weight=cash,
        allocations=tuple(normalized),
        raw=raw,
    )


def apply_strategy_budget_release(config: RunConfig, release: PortfolioRelease) -> RunConfig:
    """Overlay FPE budgets onto a stable SAA roster without importing FPE code."""
    configured = {row.strategy_id: row for row in config.allocations}
    released = {str(row["strategy_id"]): row for row in release.allocations}
    unknown = sorted(set(released) - set(configured))
    if unknown:
        raise ValueError("Portfolio Release contains strategies outside the SAA roster: " + ", ".join(unknown))
    rows: list[StrategyAllocation] = []
    for sid, current in configured.items():
        source = released.get(sid)
        weight = float(source["allocation"]) if source is not None else 0.0
        if weight > 1e-9 and (not current.enabled or current.participation_role == "DISABLED"):
            raise ValueError(f"Portfolio Release allocates a disabled SAA roster row: {sid}")
        if source is not None and source.get("version") is not None and current.version is not None:
            if str(source["version"]) != str(current.version):
                raise ValueError(f"Portfolio Release version mismatch for {sid}")
        rows.append(replace(current, allocation=weight))
    result = replace(config, allocations=tuple(rows))
    validate_config(result)
    return result


def load_portfolio_approval(path: Path, release: PortfolioRelease) -> PortfolioApproval:
    """Validate a human approval receipt bound to exactly one FPE decision."""
    path = path.expanduser().resolve()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read Portfolio Release approval: {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("Portfolio Release approval payload must be a JSON object")
    if raw.get("schema_version") != "portfolio_release_approval/1.0":
        raise ValueError("unsupported Portfolio Release approval schema")
    if raw.get("status") != "APPROVED" or raw.get("approved_for") != "FORWARD_PAPER":
        raise ValueError("Portfolio Release is not approved for FORWARD_PAPER")
    expected = (release.portfolio_release_id, release.decision_sha256, release.policy_sha256)
    actual = (
        str(raw.get("portfolio_release_id") or ""),
        str(raw.get("decision_sha256") or ""),
        str(raw.get("policy_sha256") or ""),
    )
    if actual != expected:
        raise ValueError("Portfolio Release approval is bound to another decision")
    if str(raw.get("portfolio_release_sha256") or "") != release.file_sha256:
        raise ValueError("Portfolio Release approval file hash does not match the release bytes")
    approved_by = str(raw.get("approved_by") or "").strip()
    approved_at = str(raw.get("approved_at") or "").strip()
    if not approved_by or not approved_at:
        raise ValueError("Portfolio Release approval requires approved_by and approved_at")
    return PortfolioApproval(path, sha256_file(path), approved_by, approved_at, raw)
