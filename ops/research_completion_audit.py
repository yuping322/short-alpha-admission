#!/usr/bin/env python3
"""Produce a fail-closed evidence matrix for the current research package."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import yaml

PROJECT = Path(__file__).resolve().parents[1]
WORKSPACE = PROJECT
DEFAULT_RUN = "framework_smoke_batch1_20260713b"
DEFAULT_REVIEW = "four_strategy_baseline_20260713"
DEFAULT_BOOK = "forward_paper_daily_v8_standalone_v1"
DEFAULT_BASELINE = "four_strategy_baseline_20260713"
DEFAULT_FORWARD_POLICY = "activation_policy.forward_holdout_v1.yaml"

from short_alpha_admission.artifacts.baseline import compare_baseline
from short_alpha_admission.infrastructure.paths import canonical_output_root
from short_alpha_admission.infrastructure.files import sha256_file
from short_alpha_admission.plugins.resources import extension_resource
from ops.forward_paper_check import build_book_status


def _present(path: Path) -> dict[str, object]:
    return {"status": "PASS" if path.exists() else "MISSING", "path": str(path)}


def _csv(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    try:
        return pd.read_csv(path)
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def _artifact_integrity(manifest_path: Path, artifact_name: str) -> dict[str, object]:
    artifact = manifest_path.parent / artifact_name
    if not manifest_path.exists() or not artifact.exists():
        return {"status": "MISSING", "artifact": str(artifact)}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        expected = (manifest.get("artifacts", {}) or {}).get(artifact_name)
    except (OSError, json.JSONDecodeError):
        return {"status": "BLOCK", "artifact": str(artifact), "reason": "invalid_manifest"}
    actual = sha256_file(artifact)
    return {
        "status": "PASS" if expected == actual else "BLOCK",
        "artifact": str(artifact),
        "expected_sha256": expected,
        "actual_sha256": actual,
    }


def _manifest_contract(manifest_path: Path) -> dict[str, object]:
    """Check that a run can be compared without guessing its inputs."""
    required = {
        "runtime_source_sha256": "runtime_source_sha256",
        "resolved_config.config_sha256": ("resolved_config", "config_sha256"),
        "market_data.snapshot_sha256": ("market_data", "snapshot_sha256"),
    }
    if not manifest_path.exists():
        return {"status": "MISSING", "missing": list(required)}
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"status": "BLOCK", "missing": list(required), "reason": "invalid_manifest"}
    missing = []
    for label, path in required.items():
        value = payload
        for key in (path if isinstance(path, tuple) else (path,)):
            value = value.get(key) if isinstance(value, dict) else None
        if value in (None, ""):
            missing.append(label)
    strategies = payload.get("strategies") or []
    strategy_missing = [
        str(item.get("strategy_id", "unknown"))
        for item in strategies
        if not item.get("strategy_version") or not item.get("card_sha256")
    ]
    if not strategies:
        missing.append("strategies")
    if strategy_missing:
        missing.append("strategies[*].strategy_version/card_sha256")
    return {
        "status": "PASS" if not missing else "BLOCK",
        "missing": missing,
        "strategy_count": len(strategies),
        "strategy_missing": strategy_missing,
        "artifact_count": len(payload.get("artifacts") or {}),
    }


def _all_artifacts_integrity(manifest_path: Path) -> dict[str, object]:
    """Verify every immutable artifact listed by the run manifest."""
    if not manifest_path.exists():
        return {"status": "MISSING", "checked": 0, "mismatches": []}
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"status": "BLOCK", "checked": 0, "mismatches": ["invalid_manifest"]}
    mismatches = []
    artifacts = payload.get("artifacts") or {}
    for name, expected in artifacts.items():
        path = manifest_path.parent / name
        actual = sha256_file(path) if path.exists() else None
        if actual != expected:
            mismatches.append(name)
    return {
        "status": "PASS" if not mismatches else "BLOCK",
        "checked": len(artifacts),
        "mismatches": mismatches,
    }


def _classify_baseline_change(identity: dict[str, object]) -> dict[str, object]:
    """Translate hash differences into a comparison warning for reviewers."""
    changes = identity.get("changes") or {}
    categories: set[str] = set()
    if "strategies" in changes:
        categories.add("strategy_definition")
    if "market_data_snapshot_sha256" in changes:
        categories.add("market_data")
    if {"config_sha256", "primary_scenario", "periods"}.intersection(changes):
        categories.add("methodology_or_execution")
    if {"runtime_source_sha256", "git"}.intersection(changes):
        categories.add("runtime_or_framework")
    if not categories:
        interpretation = "UNCHANGED_CONTRACT"
    elif categories == {"strategy_definition"}:
        interpretation = "STRATEGY_CHANGE_ONLY"
    elif "market_data" in categories or "methodology_or_execution" in categories:
        interpretation = "DATA_OR_METHODOLOGY_CHANGED"
    elif categories == {"runtime_or_framework"}:
        interpretation = "RUNTIME_OR_FRAMEWORK_CHANGED"
    else:
        interpretation = "MULTIPLE_CONTRACTS_CHANGED"
    return {
        "status": identity.get("status", "UNKNOWN"),
        "categories": sorted(categories),
        "interpretation": interpretation,
        "direct_strategy_comparison_allowed": interpretation in {
            "UNCHANGED_CONTRACT", "STRATEGY_CHANGE_ONLY",
        },
    }


def _latest_regime_snapshot(workspace: Path) -> Path | None:
    root = canonical_output_root(workspace) / "regime_checks"
    candidates = sorted(root.glob("trade_date=*/regime_snapshot.json"))
    return candidates[-1] if candidates else None


def audit_blockers(checks: dict[str, object]) -> list[str]:
    """Return every evidence check that prevents a complete research package."""
    blockers: list[str] = []
    pass_checks = (
        "run_complete",
        "fixed_html",
        "html_manifest",
        "html_manifest_integrity",
        "run_manifest_contract",
        "run_manifest_artifacts_integrity",
        "oos_period_boards",
        "yearly_board",
        "health_board",
        "lhb_diagnosis",
        "lhb_horizon_diagnosis",
        "strategy_disposition",
        "gate_holdout",
        "market_regime_snapshot",
    )
    for name in pass_checks:
        if (checks.get(name) or {}).get("status") != "PASS":
            blockers.append(name)

    baseline = checks.get("baseline_identity") or {}
    if baseline.get("status") not in {"UNCHANGED", "CHANGED"}:
        blockers.append("baseline_identity")
    classification = checks.get("baseline_change_classification") or {}
    if (
        classification.get("status") not in {"UNCHANGED", "CHANGED"}
        or classification.get("interpretation")
        not in {"UNCHANGED_CONTRACT", "STRATEGY_CHANGE_ONLY"}
    ):
        blockers.append("baseline_change_classification")
    if (checks.get("forward_gate_policy") or {}).get("status") != "FROZEN_CANDIDATE":
        blockers.append("forward_gate_policy")

    paper = checks.get("forward_paper_book") or {}
    if paper.get("status") not in {"READY", "READY_CLOSED"}:
        blockers.append("forward_paper_book")
    if int(paper.get("qualifying_forward_session_count", 0)) < 60:
        blockers.append("forward_paper_sessions")
    return blockers


def build_audit(
    run_dir: Path,
    html_dir: Path,
    book_dir: Path,
    registry: Path,
    baseline_name: str,
    regime_snapshot: Path | None = None,
    forward_policy: Path | None = None,
) -> dict[str, object]:
    run_dir, html_dir, book_dir, registry = [p.expanduser().resolve() for p in (run_dir, html_dir, book_dir, registry)]
    checks: dict[str, object] = {}
    status_path = run_dir / "run_status.json"
    status = json.loads(status_path.read_text(encoding="utf-8")) if status_path.exists() else {}
    checks["run_complete"] = {"status": "PASS" if status.get("status") == "COMPLETE" else "BLOCK", "run_status": status.get("status")}
    try:
        checks["baseline_identity"] = compare_baseline(run_dir, registry, baseline_name)
    except Exception as exc:
        checks["baseline_identity"] = {"status": "BLOCK", "reason": f"{type(exc).__name__}: {exc}"}
    checks["baseline_change_classification"] = _classify_baseline_change(checks["baseline_identity"])
    checks["fixed_html"] = _present(html_dir / "longitudinal_report.html")
    checks["html_manifest"] = _present(html_dir / "manifest.json")
    checks["html_manifest_integrity"] = _artifact_integrity(html_dir / "manifest.json", "longitudinal_report.html")
    checks["run_manifest_contract"] = _manifest_contract(run_dir / "manifest.json")
    checks["run_manifest_artifacts_integrity"] = _all_artifacts_integrity(run_dir / "manifest.json")
    period = _csv(run_dir / "review_period_board.csv")
    yearly = _csv(run_dir / "review_yearly_board.csv")
    checks["oos_period_boards"] = {
        "status": "PASS" if not period.empty and {"research", "validation", "lockbox"}.issubset(set(period.get("period_label", []))) else "MISSING",
        "rows": int(len(period)),
        "periods": sorted(period.get("period_label", pd.Series(dtype="object")).dropna().astype(str).unique().tolist()),
    }
    checks["yearly_board"] = {"status": "PASS" if not yearly.empty else "MISSING", "rows": int(len(yearly))}
    checks["health_board"] = {"status": "PASS" if not _csv(html_dir / "review_health_check_board.csv").empty else "MISSING"}
    checks["lhb_diagnosis"] = {"status": "PASS" if not _csv(html_dir / "review_lhb_diagnosis.csv").empty else "MISSING"}
    checks["lhb_horizon_diagnosis"] = {"status": "PASS" if not _csv(html_dir / "review_lhb_horizon_diagnosis.csv").empty else "MISSING"}
    disposition = _csv(html_dir / "review_strategy_disposition.csv")
    checks["strategy_disposition"] = {
        "status": "PASS" if not disposition.empty and disposition["application_status"].eq("HUMAN_REVIEW_ONLY_NOT_APPLIED").all() else "BLOCK",
        "rows": int(len(disposition)),
    }
    gate = _csv(html_dir / "review_gate_evidence_status.csv")
    forward_gate = _csv(html_dir / "review_forward_gate_evidence_status.csv")
    checks["gate_holdout"] = {
        "status": "PASS" if not forward_gate.empty and forward_gate["independent_holdout_status"].eq("PASS").all() else "NOT_INDEPENDENT",
        "rows": int(len(gate)),
        "statuses": sorted(gate["independent_holdout_status"].dropna().unique().tolist()) if not gate.empty else [],
        "forward_rows": int(len(forward_gate)),
        "forward_statuses": sorted(forward_gate["independent_holdout_status"].dropna().unique().tolist()) if not forward_gate.empty else [],
    }
    policy_payload = {}
    if forward_policy and forward_policy.exists():
        policy_payload = yaml.safe_load(forward_policy.read_text(encoding="utf-8")) or {}
    policy_frozen = bool(policy_payload.get("policy_frozen_before"))
    policy_candidate = policy_payload.get("evidence_class") == "forward_holdout_candidate"
    no_production = all(not bool((rule or {}).get("current_production_eligible", False)) for rule in (policy_payload.get("strategies", {}) or {}).values())
    checks["forward_gate_policy"] = {
        "status": "FROZEN_CANDIDATE" if policy_frozen and policy_candidate and no_production else "BLOCK",
        "policy_version": policy_payload.get("policy_version"),
        "policy_frozen_before": policy_payload.get("policy_frozen_before"),
        "evidence_class": policy_payload.get("evidence_class"),
        "production_eligible_any": not no_production,
    }
    paper = build_book_status(book_dir, PROJECT)
    checks["forward_paper_book"] = paper
    checks["market_regime_snapshot"] = _present(regime_snapshot) if regime_snapshot else {"status": "NOT_PROVIDED"}
    blockers = audit_blockers(checks)
    return {
        "schema_version": "research_completion_audit/1.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "overall_status": "INCOMPLETE_RESEARCH" if blockers else "EVIDENCE_COMPLETE_PENDING_HUMAN_ADMISSION",
        "blockers": blockers,
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", default=DEFAULT_RUN)
    parser.add_argument("--book-id", default=DEFAULT_BOOK)
    parser.add_argument("--baseline-name", default=DEFAULT_BASELINE)
    parser.add_argument("--review-dir", help="versioned longitudinal review directory; defaults to the fixed baseline review")
    parser.add_argument("--output")
    args = parser.parse_args()
    state = canonical_output_root(PROJECT)
    run_dir = state / "runs" / args.run_id
    if args.review_dir:
        html_dir = Path(args.review_dir).expanduser()
    else:
        review_name = DEFAULT_REVIEW if args.run_id == DEFAULT_RUN else args.run_id
        html_dir = state / "longitudinal" / review_name
    book_dir = state / "paper" / args.book_id
    registry = state / "baseline_registry.json"
    regime = _latest_regime_snapshot(WORKSPACE)
    forward_policy = extension_resource("config", "regime", DEFAULT_FORWARD_POLICY)
    output = Path(args.output).expanduser() if args.output else state / "audits/research_completion_audit.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    payload = build_audit(run_dir, html_dir, book_dir, registry, args.baseline_name, regime, forward_policy)
    output.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
    return 0 if payload["overall_status"] != "INCOMPLETE_RESEARCH" else 2


if __name__ == "__main__":
    raise SystemExit(main())
