import hashlib
import json

import pytest
import yaml

from short_alpha_admission.contracts.portfolio_release import load_portfolio_release


def digest(value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def test_strict_fpe_budget_verifies_original_decision_and_sidecars(tmp_path):
    output = tmp_path / "output"
    request = tmp_path / "request"
    output.mkdir()
    request.mkdir()
    spec = dict(run_id="sample", decision_at="2026-12-20T18:00:00+08:00",
                known_at_cutoff="2026-12-20T17:00:00+08:00", seed=42,
                valid_from="2026-12-21", decision_level="STRATEGY_BUDGET")
    solution = dict(status="OPTIMAL", cash_weight=0.8, allocations=[
        dict(strategy_id="alpha", allocation=0.2, selected=True, reason="选中"),
    ])
    inputs = dict(component={"plugin_id": "fpe.decision.strategy_budget"},
                  input_hashes={"strategy_returns": "1" * 64})
    policy = "a" * 64
    sha = digest(dict(schema_version="portfolio_decision_core/2.0", **inputs,
                      context=dict(spec, policy_sha256=policy), solution=solution))
    ids = dict(portfolio_release_id=f"pr-{sha[:20]}", policy_sha256=policy,
               decision_sha256=sha, run_id=spec["run_id"])
    receipt = dict(schema_version="optimizer_receipt/1.0", seed=42, **inputs, **ids)
    release = dict(schema_version="portfolio_release/1.0", **ids, **solution,
                   decision_level=spec["decision_level"], valid_from=spec["valid_from"],
                   created_at=spec["decision_at"], optimizer_receipt_sha256=digest(receipt),
                   audit={"status": "PASS", "total_allocation": 0.2})
    path = output / "portfolio_release.json"
    rc = output / "optimizer_receipt.json"
    spec_path = request / "resolved_run_spec.yaml"
    path.write_text(json.dumps(release))
    assert load_portfolio_release(path, verify_decision_sha=False).decision_sha256 == sha
    with pytest.raises(ValueError, match="receipt"):
        load_portfolio_release(path, verify_decision_sha=True)
    rc.write_text(json.dumps(receipt))
    spec_path.write_text(yaml.safe_dump(dict(spec, schema_version="run_spec/2.0")))
    assert load_portfolio_release(path, verify_decision_sha=True).decision_sha256 == sha
    changed = dict(release, cash_weight=0.7, audit={"status": "PASS", "total_allocation": 0.3},
                   allocations=[dict(solution["allocations"][0], allocation=0.3)])
    path.write_text(json.dumps(changed))
    with pytest.raises(ValueError, match="canonical"):
        load_portfolio_release(path, verify_decision_sha=True)
    path.write_text(json.dumps(release))
    rc.write_text(json.dumps(dict(receipt, seed=11)))
    with pytest.raises(ValueError, match="receipt"):
        load_portfolio_release(path, verify_decision_sha=True)
    rc.write_text(json.dumps(receipt))
    spec_path.write_text(yaml.safe_dump(dict(spec, schema_version="run_spec/2.0", known_at_cutoff="changed")))
    with pytest.raises(ValueError, match="canonical"):
        load_portfolio_release(path, verify_decision_sha=True)
