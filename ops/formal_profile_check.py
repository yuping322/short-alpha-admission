#!/usr/bin/env python3
"""Fail closed when the formal paper profile diverges from reviewed decisions."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import yaml

from short_alpha_admission.config import load_config


def validate_formal_profile(
    project_root: Path, profile_path: Path, decision_path: Path,
) -> dict[str, object]:
    config = load_config(profile_path, project_root=project_root)
    decision = yaml.safe_load(decision_path.read_text(encoding="utf-8")) or {}
    expected = decision.get("decisions") or {}
    errors: list[str] = []
    if config.mode != "paper_daily":
        errors.append(f"formal profile mode must be paper_daily, got {config.mode}")
    if decision.get("schema_version") != "formal_promotion_decisions/1.0":
        errors.append("unsupported formal promotion decision schema")
    if str(decision.get("profile")) != profile_path.name:
        errors.append("decision profile name does not match selected profile")

    actual = {item.strategy_id: item for item in config.allocations}
    if set(actual) != set(expected):
        errors.append(
            "formal strategy set differs from reviewed decisions: "
            f"missing={sorted(set(expected) - set(actual))}, "
            f"extra={sorted(set(actual) - set(expected))}"
        )
    for strategy_id, reviewed in expected.items():
        allocation = actual.get(strategy_id)
        if allocation is None:
            continue
        reviewed_state = str(reviewed.get("run_state", ""))
        reviewed_weight = float(reviewed.get("allocation", 0.0))
        if allocation.run_state != reviewed_state:
            errors.append(
                f"{strategy_id} run_state={allocation.run_state} differs from reviewed {reviewed_state}"
            )
        if abs(float(allocation.allocation) - reviewed_weight) > 1e-12:
            errors.append(
                f"{strategy_id} allocation={allocation.allocation} differs from reviewed {reviewed_weight}"
            )

    active_weight = sum(
        float(item.allocation) for item in config.allocations if item.run_state == "ACTIVE"
    )
    max_active = float(decision.get("max_total_active_allocation", 0.0))
    if active_weight > max_active + 1e-12:
        errors.append(f"active allocation {active_weight} exceeds reviewed cap {max_active}")
    if decision.get("broker_live_eligible") is not False:
        errors.append("decision must explicitly keep this roster in paper-only scope")

    return {
        "schema_version": "formal_profile_check/1.0",
        "status": "BLOCK" if errors else "PASS",
        "profile": str(profile_path),
        "decision": str(decision_path),
        "active_allocation": active_weight,
        "broker_live_eligible": False,
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--decision", type=Path, required=True)
    args = parser.parse_args(argv)
    result = validate_formal_profile(
        args.project_root.resolve(), args.profile.resolve(), args.decision.resolve(),
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
