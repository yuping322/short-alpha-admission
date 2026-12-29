from __future__ import annotations

import json
from pathlib import Path

import pytest

from short_alpha_admission.contracts.portfolio_release import (
    _canonical_strategy_budget_sha256,
    apply_strategy_budget_release,
    build_portfolio_approval,
    build_strategy_budget_release,
    load_portfolio_approval,
    load_portfolio_release,
)
from short_alpha_admission.plugins.registry import build_registry
from short_alpha_admission_extensions.config import ConfigCatalog


PROJECT = Path(__file__).resolve().parents[1]
def _write_release(path: Path, *, selected: bool = True) -> Path:
    policy = "b" * 64
    allocations = [{
        "strategy_id": "micro_cap_core_v2",
        "version": "v2",
        "allocation": 0.3,
        "selected": selected,
        "reason": "SELECTED",
    }]
    decision = _canonical_strategy_budget_sha256(
        policy_sha256=policy,
        valid_from="2026-09-01",
        valid_until=None,
        allocations=allocations,
        cash_weight=0.7,
    )
    payload = {
        "schema_version": "portfolio_release/1.0",
        "portfolio_release_id": f"pr-{decision[:20]}",
        "decision_sha256": decision,
        "policy_sha256": policy,
        "decision_level": "STRATEGY_BUDGET",
        "status": "OPTIMAL",
        "valid_from": "2026-09-01",
        "cash_weight": 0.7,
        "allocations": allocations,
        "audit": {"status": "PASS", "hard_constraint_violations": [], "total_allocation": 0.3},
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_fpe_release_is_the_only_runtime_allocation_overlay(tmp_path: Path) -> None:
    config = ConfigCatalog.run_config("unified_portfolio_v1", project_root=PROJECT)
    release = load_portfolio_release(_write_release(tmp_path / "release.json"), as_of="2026-09-08")
    overlaid = apply_strategy_budget_release(config, release)
    weights = {row.strategy_id: row.allocation for row in overlaid.allocations}
    assert weights["micro_cap_core_v2"] == 0.3
    assert sum(weights.values()) == pytest.approx(0.3)
    row = next(row for row in overlaid.allocations if row.strategy_id == "micro_cap_core_v2")
    assert row.participation_role == "ALLOCATED"


def test_release_rejects_selected_flag_as_a_second_state_machine(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="selected flag disagrees"):
        load_portfolio_release(_write_release(tmp_path / "release.json", selected=False))


def test_unified_profile_has_no_run_state() -> None:
    config = ConfigCatalog.run_config("unified_portfolio_v1", project_root=PROJECT)
    assert config.schema_version == "runtime_config/2.0"
    assert all(row.run_state is None for row in config.allocations)


def test_human_approval_is_bound_to_the_exact_release(tmp_path: Path) -> None:
    release = load_portfolio_release(_write_release(tmp_path / "release.json"))
    approval_path = tmp_path / "approval.json"
    approval_path.write_text(json.dumps({
        "schema_version": "portfolio_release_approval/1.0",
        "status": "APPROVED",
        "approved_for": "FORWARD_PAPER",
        "portfolio_release_id": release.portfolio_release_id,
        "decision_sha256": release.decision_sha256,
        "policy_sha256": release.policy_sha256,
        "portfolio_release_sha256": release.file_sha256,
        "approved_by": "portfolio_committee",
        "approved_at": "2026-09-07T18:00:00+08:00",
    }), encoding="utf-8")
    approval = load_portfolio_approval(approval_path, release)
    assert approval.approved_by == "portfolio_committee"


def test_approval_helper_seals_release_file_bytes(tmp_path: Path) -> None:
    release_path = _write_release(tmp_path / "release.json")
    release = load_portfolio_release(release_path)
    payload = build_portfolio_approval(
        release_path, approved_by="committee", approved_at="2026-09-07T18:00:00+08:00",
    )
    assert payload["portfolio_release_sha256"] == release.file_sha256
    assert payload["broker_live_eligible"] is False


def test_python_config_catalog_exposes_the_same_unified_roster() -> None:
    config = ConfigCatalog.run_config("unified_portfolio_v1", project_root=PROJECT)
    # The inventory test owns the count. Check membership and versions here.
    candidate_only = {
        "ind_neutral_quality_cashflow_20d_v1",
        "csi500_turnover_conditional_pv_val_v1",
        "industry_net_high_reversal_v1",
        "ah_relative_value_v1",
    }
    registry = build_registry(PROJECT)
    assert candidate_only <= registry.keys()
    assert sorted((row.strategy_id, row.version) for row in config.allocations) == sorted(
        (sid, spec.version) for sid, spec in registry.items() if sid not in candidate_only
    )
    assert all(row.run_state is None for row in config.allocations)
    assert config.portfolio_risk.max_total_weight == 0.80
    assert config.portfolio_risk.max_single_name_weight == 0.05
    assert config.portfolio_risk.max_industry_weight == 0.25


def test_build_strategy_budget_release_round_trip(tmp_path: Path) -> None:
    config = ConfigCatalog.run_config("unified_portfolio_v1", project_root=PROJECT)
    allocs = {
        "sue_pead_v1": 0.24,
        "structure_repair_d15": 0.20,
        "panic_rebound_v1": 0.16,
        "cgo_disposition_v1_d15": 0.12,
        "regime_continuous_allocation_v1": 0.08,
    }
    payload = build_strategy_budget_release(
        allocs,
        valid_from="2026-12-07",
        valid_until="2027-03-31",
        policy_id="p_alpha5_lowto_forward_paper_v1",
    )
    release_path = tmp_path / "p_alpha5_release.json"
    release_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    release = load_portfolio_release(release_path, as_of="2026-12-10")
    overlaid = apply_strategy_budget_release(config, release)
    active = {row.strategy_id: row.allocation for row in overlaid.allocations if row.allocation > 0}
    assert active == pytest.approx(allocs)
    assert release.cash_weight == pytest.approx(0.20)

    approval_payload = build_portfolio_approval(
        release_path, approved_by="portfolio_owner", approved_at="2026-12-07T09:00:00+08:00",
    )
    approval_path = tmp_path / "p_alpha5_approval.json"
    approval_path.write_text(json.dumps(approval_payload, indent=2), encoding="utf-8")
    approval = load_portfolio_approval(approval_path, release)
    assert approval.approved_by == "portfolio_owner"
    assert approval_payload["broker_live_eligible"] is False

