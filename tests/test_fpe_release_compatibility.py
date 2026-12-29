"""Consumer fixtures only. No real permissions, account writes or FPE imports."""

from dataclasses import replace
import hashlib
import json
from pathlib import Path

import pytest

from scripts.review_fpe_compatibility import RECEIPT, RELEASE, SPEC, review
from short_alpha_admission.contracts.portfolio_release import (
    apply_strategy_budget_release,
    build_portfolio_approval,
    build_strategy_budget_release,
    load_portfolio_approval,
    load_portfolio_release,
)
from short_alpha_admission.plugins.configs import run_config


ROOT = Path(__file__).resolve().parents[1]


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _demo_fixture(root):
    """Two funded rows let the regression change weights without changing the total."""
    params = dict(run_id="test", decision_at="2026-09-03T18:00:00+08:00",
                  known_at_cutoff="2026-09-03T17:00:00+08:00", valid_from="2026-09-04",
                  decision_level="STRATEGY_BUDGET", seed=77)
    solution = dict(status="OPTIMAL", cash_weight=0.2, allocations=[
        dict(strategy_id=sid, version="v1", allocation=0.4, selected=True, reason="SELECTED")
        for sid in ("test_a", "test_b")
    ])
    inputs = dict(component={"plugin_id": "fpe.decision.strategy_budget"},
                  input_hashes={"strategy_returns": "c" * 64})
    policy = "a" * 64
    sha = _digest(dict(schema_version="portfolio_decision_core/2.0", **inputs,
                       context=dict(params, policy_sha256=policy), solution=solution))
    ids = dict(portfolio_release_id=f"pr-{sha[:20]}", policy_sha256=policy,
               decision_sha256=sha, run_id=params["run_id"])
    receipt = dict(schema_version="optimizer_receipt/1.0", seed=77, **inputs, **ids)
    release = dict(schema_version="portfolio_release/1.0", **ids, **solution,
                   decision_level=params["decision_level"], valid_from=params["valid_from"],
                   created_at=params["decision_at"], optimizer_receipt_sha256=_digest(receipt),
                   audit={"status": "PASS", "total_allocation": 0.8})
    for filename, payload in ((RELEASE, release), (RECEIPT, receipt),
                              (SPEC, dict(params, schema_version="run_spec/2.0"))):
        (root / filename).parent.mkdir(parents=True, exist_ok=True)
        (root / filename).write_text(json.dumps(payload))
    return sha


def test_demo_review_checks_independent_pin_and_leaves_source_intact(tmp_path):
    sha = _demo_fixture(tmp_path)
    original = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="independent pin"):
        review(tmp_path)
    result = review(tmp_path, expected_decision=sha)
    assert result["approved_for_execution"] is False
    assert set(result["rejections"]) == {
        "demo_names", "too_early", "weight_swap", "version", "decision_level",
        "receipt", "missing_receipt", "missing_spec", "spec_seed", "unbound_until_local",
        "unbound_until_utc", "unbound_until_plus_second", "missing_approval",
    }
    assert original == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(RuntimeError, match="invalid input was accepted"):
        review(tmp_path, expected_decision=sha, timed_bundle=tmp_path)


def test_separate_saa_fixture_exercises_real_roster_and_day_expiry(tmp_path):
    # A local, date-only contract. Do not infer timestamp support in the FPE decision core.
    config = run_config("unified_portfolio_v1", project_root=ROOT)
    allocations = {"panic_rebound_v1": 0.15, "structure_repair_d15": 0.20}
    payload = build_strategy_budget_release(
        allocations, versions={sid: "v1" for sid in allocations},
        valid_from="2026-09-04", valid_until="2026-09-10", policy_id="fixture_only",
    )
    release_file = tmp_path / "local.json"
    release_file.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="not valid on"):
        load_portfolio_release(release_file, as_of="2026-09-11")
    release = load_portfolio_release(release_file, as_of="2026-09-10")
    result = apply_strategy_budget_release(config, release)
    assert {r.strategy_id: r.allocation for r in result.allocations if r.allocation} == allocations
    assert release.cash_weight == pytest.approx(0.65)
    for change, reason in ((dict(version="v99"), "version mismatch"), (dict(enabled=False), "disabled")):
        modified = replace(config, allocations=tuple(
            replace(r, **change) if r.strategy_id == "panic_rebound_v1" else r
            for r in config.allocations
        ))
        with pytest.raises(ValueError, match=reason):
            apply_strategy_budget_release(modified, release)


def test_approval_bound_to_release_bytes_and_paper_scope(tmp_path):
    release_file = tmp_path / "local.json"
    release_file.write_text(json.dumps(build_strategy_budget_release(
        {"fixture_only": 0.2}, valid_from="2026-09-04", policy_id="fixture_only",
    )))
    approval = build_portfolio_approval(
        release_file, approved_by="test_fixture", approved_at="2026-09-03T12:00:00Z",
    )
    release = load_portfolio_release(release_file)
    receipt = tmp_path / "test_approval.json"
    for update, reason in (
        (dict(status="REVOKED"), "not approved"),
        (dict(approved_for="LIVE"), "not approved"),
        (dict(approved_by=" "), "requires approved_by"),
        (dict(approved_at="2026-09-03T12:00:00"), "timezone"),
        (dict(policy_sha256="a" * 64), "another decision"),
    ):
        receipt.write_text(json.dumps(dict(approval, **update)))
        with pytest.raises(ValueError, match=reason):
            load_portfolio_approval(receipt, release)
    receipt.write_text(json.dumps(approval))
    assert load_portfolio_approval(receipt, release).approved_by == "test_fixture"
    release_file.write_text(release_file.read_text() + "\n")
    with pytest.raises(ValueError, match="file hash"):
        load_portfolio_approval(receipt, load_portfolio_release(release_file))
