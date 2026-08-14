from __future__ import annotations

from ops.research_completion_audit import (
    DEFAULT_BASELINE,
    DEFAULT_BOOK,
    DEFAULT_RUN,
    _classify_baseline_change,
    audit_blockers,
)


def _complete_checks() -> dict[str, object]:
    checks = {
        name: {"status": "PASS"}
        for name in (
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
    }
    checks.update({
        "baseline_identity": {"status": "UNCHANGED"},
        "baseline_change_classification": {
            "status": "UNCHANGED",
            "interpretation": "UNCHANGED_CONTRACT",
        },
        "forward_gate_policy": {"status": "FROZEN_CANDIDATE"},
        "forward_paper_book": {
            "status": "READY",
            "qualifying_forward_session_count": 60,
        },
    })
    return checks


def test_complete_audit_has_no_blockers() -> None:
    assert audit_blockers(_complete_checks()) == []


def test_audit_blocks_every_previously_omitted_evidence_check() -> None:
    checks = _complete_checks()
    checks["run_complete"] = {"status": "BLOCK"}
    checks["health_board"] = {"status": "MISSING"}
    checks["lhb_diagnosis"] = {"status": "MISSING"}
    checks["strategy_disposition"] = {"status": "BLOCK"}
    checks["forward_gate_policy"] = {"status": "BLOCK"}
    checks["forward_paper_book"] = {
        "status": "INVALID_POLICY",
        "qualifying_forward_session_count": 59,
    }
    checks["market_regime_snapshot"] = {"status": "NOT_PROVIDED"}

    assert set(audit_blockers(checks)) >= {
        "run_complete",
        "health_board",
        "lhb_diagnosis",
        "strategy_disposition",
        "forward_gate_policy",
        "forward_paper_book",
        "forward_paper_sessions",
        "market_regime_snapshot",
    }


def test_data_or_methodology_change_blocks_direct_baseline_comparison() -> None:
    checks = _complete_checks()
    checks["baseline_identity"] = {"status": "CHANGED"}
    checks["baseline_change_classification"] = {
        "status": "CHANGED",
        "interpretation": "DATA_OR_METHODOLOGY_CHANGED",
    }

    assert "baseline_change_classification" in audit_blockers(checks)


def test_default_audit_targets_match_current_state_documents() -> None:
    assert DEFAULT_RUN == "framework_smoke_batch1_20260713b"
    assert DEFAULT_BOOK == "forward_paper_daily_v9_standalone_v1"
    assert DEFAULT_BASELINE == "four_strategy_baseline_20260713"


def test_unchanged_baseline_allows_direct_comparison() -> None:
    result = _classify_baseline_change({"status": "UNCHANGED", "changes": {}})
    assert result["direct_strategy_comparison_allowed"] is True
