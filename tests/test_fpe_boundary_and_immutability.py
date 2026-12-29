"""Regression tests for Pillar 3 (FPE <-> SAA boundary) and Pillar 4 (Paper state & immutability)."""

from __future__ import annotations

import fcntl
import json
from pathlib import Path

import pytest
import yaml

from short_alpha_admission.contracts.portfolio_release import (
    build_portfolio_approval,
    build_strategy_budget_release,
    load_portfolio_approval,
    load_portfolio_release,
)
from short_alpha_admission.paper.main import run_paper_daily
from short_alpha_admission.workflows.paper import book_status


def _write_canonical_release(tmp_path: Path) -> Path:
    payload = build_strategy_budget_release(
        {"sue_pead_v1": 0.25, "panic_rebound_v1": 0.15},
        valid_from="2026-12-01",
        valid_until="2026-12-31",
        policy_id="audit_policy_v1",
    )
    path = tmp_path / "portfolio_release.json"
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def test_p0_load_portfolio_release_verifies_decision_sha_by_default(tmp_path: Path) -> None:
    """P0-5: Tampered canonical portfolio_release.json must be rejected by default without opt-in flag."""
    path = _write_canonical_release(tmp_path)
    # Untampered passes by default
    clean = load_portfolio_release(path, as_of="2026-12-10")
    assert clean.status == "OPTIMAL"

    # Tamper allocation weight & cash_weight while keeping sum=1 and original decision_sha256
    tampered = json.loads(path.read_text(encoding="utf-8"))
    tampered["allocations"][0]["allocation"] = 0.25
    tampered["allocations"][1]["allocation"] = 0.25
    tampered["cash_weight"] = 0.50
    tampered["audit"]["total_allocation"] = 0.50
    tampered_path = tmp_path / "tampered_release.json"
    tampered_path.write_text(json.dumps(tampered, indent=2), encoding="utf-8")

    with pytest.raises(ValueError, match="decision_sha256"):
        load_portfolio_release(tampered_path, as_of="2026-12-10")


def test_p0_fpe_bundle_release_verifies_sidecars_by_default(tmp_path: Path) -> None:
    """P0-5: FPE-originated release (with optimizer_receipt_sha256) must verify sidecar receipt & spec by default."""
    import hashlib

    def digest(val: dict) -> str:
        raw = json.dumps(val, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    output = tmp_path / "output"
    request = tmp_path / "request"
    output.mkdir()
    request.mkdir()
    spec = {
        "run_id": "fpe_audit_run",
        "decision_at": "2026-12-20T18:00:00+08:00",
        "known_at_cutoff": "2026-12-20T17:00:00+08:00",
        "seed": 7,
        "valid_from": "2026-12-21",
        "decision_level": "STRATEGY_BUDGET",
    }
    solution = {
        "status": "OPTIMAL",
        "cash_weight": 0.75,
        "allocations": [{"strategy_id": "sue_pead_v1", "allocation": 0.25, "selected": True, "reason": "OK"}],
    }
    inputs = {
        "component": {"plugin_id": "fpe.decision.strategy_budget"},
        "input_hashes": {"strategy_returns": "2" * 64},
    }
    policy = "c" * 64
    sha = digest(
        {
            "schema_version": "portfolio_decision_core/2.0",
            **inputs,
            "context": {**spec, "policy_sha256": policy},
            "solution": solution,
        }
    )
    ids = {
        "portfolio_release_id": f"pr-{sha[:20]}",
        "policy_sha256": policy,
        "decision_sha256": sha,
        "run_id": spec["run_id"],
    }
    receipt = {"schema_version": "optimizer_receipt/1.0", "seed": 7, **inputs, **ids}
    release = {
        "schema_version": "portfolio_release/1.0",
        **ids,
        **solution,
        "decision_level": spec["decision_level"],
        "valid_from": spec["valid_from"],
        "created_at": spec["decision_at"],
        "optimizer_receipt_sha256": digest(receipt),
        "audit": {"status": "PASS", "total_allocation": 0.25},
    }
    rel_path = output / "portfolio_release.json"
    rel_path.write_text(json.dumps(release), encoding="utf-8")

    # Missing sidecar receipt must fail by default
    with pytest.raises(ValueError, match="receipt"):
        load_portfolio_release(rel_path, as_of="2026-12-21")

    # With valid sidecars, succeeds by default
    (output / "optimizer_receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
    (request / "resolved_run_spec.yaml").write_text(
        yaml.safe_dump({**spec, "schema_version": "run_spec/2.0"}),
        encoding="utf-8",
    )
    loaded = load_portfolio_release(rel_path, as_of="2026-12-21")
    assert loaded.decision_sha256 == sha


def test_p1_approval_rejects_naive_timestamp_without_timezone(tmp_path: Path) -> None:
    """P1-7: Portfolio approval approved_at must be timezone-aware ISO-8601."""
    rel_path = _write_canonical_release(tmp_path)
    release = load_portfolio_release(rel_path, as_of="2026-12-10")
    approval_payload = build_portfolio_approval(
        rel_path,
        approved_by="committee",
        approved_at="2026-12-01T09:00:00+08:00",
    )
    approval_payload["approved_at"] = "2026-12-01T09:00:00"  # naive, missing timezone
    ap_path = tmp_path / "approval.json"
    ap_path.write_text(json.dumps(approval_payload), encoding="utf-8")

    with pytest.raises(ValueError, match="timezone"):
        load_portfolio_approval(ap_path, release)


def test_p1_run_paper_daily_enforces_book_level_lock(tmp_path: Path) -> None:
    """P1-8: Concurrent run_paper_daily on an already-locked book must fail fast via .paper.lock."""
    book_dir = tmp_path / "paper_book"
    book_dir.mkdir(parents=True)
    lock_path = book_dir / ".paper.lock"
    with lock_path.open("w", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with pytest.raises(RuntimeError, match="locked"):
                run_paper_daily(
                    root=tmp_path / "data",
                    project_root=Path(__file__).resolve().parents[1],
                    strategy_ids=["sue_pead_v1"],
                    trade_date="2026-12-10",
                    history_start="2026-01-01",
                    output_root=book_dir,
                    run_id="lock_test",
                )
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def test_p2_book_status_detects_missing_or_corrupted_session_artifacts(tmp_path: Path) -> None:
    """P2-2: book_status must verify session_artifact_issues and not report READY on corrupted sessions."""
    book = tmp_path / "book_corrupt"
    book.mkdir()
    (book / "book_config.json").write_text(
        json.dumps({"schema_version": "paper_book/1.0", "config_id": "test_cfg", "config_sha256": "a" * 64}),
        encoding="utf-8",
    )
    session = book / "sessions" / "trade_date=2026-12-10"
    session.mkdir(parents=True)
    # Manifest claims COMPLETE and references paper_holdings.csv, but file is missing!
    (session / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "paper_session/1.0",
                "status": "COMPLETE",
                "trade_date": "2026-12-10",
                "book_kind": "FORMAL",
                "artifact_sha256": {"paper_holdings.csv": "b" * 64},
            }
        ),
        encoding="utf-8",
    )
    status = book_status(book)
    assert status["status"] == "CORRUPTED_SESSIONS"
    assert status["complete_session_count"] == 0
    assert status["corrupted_session_count"] == 1


def test_p1_daily_idempotency_rejects_cached_complete_when_session_artifact_missing(
    tmp_path: Path, monkeypatch
) -> None:
    """P1-9: run_one_day must not return cached COMPLETE manifest if committed session artifact is missing."""
    from dataclasses import replace
    from short_alpha_admission.config.app import app_config_sha256, default_app_config
    from short_alpha_admission.infrastructure.paths import canonical_output_root
    from short_alpha_admission.contracts.portfolio_release import sha256_file
    from short_alpha_admission.workflows.daily import run_one_day

    state = tmp_path / "state"
    monkeypatch.setenv("SAA_STATE_ROOT", str(state))
    app = default_app_config(tmp_path)
    app = replace(app, daily=replace(app.daily, catch_up=False, generate_review=False))

    rel_path = _write_canonical_release(tmp_path)
    ap_payload = build_portfolio_approval(
        rel_path, approved_by="committee", approved_at="2026-12-01T09:00:00+08:00"
    )
    ap_path = tmp_path / "portfolio_approval.json"
    ap_path.write_text(json.dumps(ap_payload), encoding="utf-8")

    trade_date = "2026-12-10"
    root = canonical_output_root(tmp_path)
    daily_manifest = root / "daily" / f"trade_date={trade_date}" / "manifest.json"
    daily_manifest.parent.mkdir(parents=True, exist_ok=True)
    daily_manifest.write_text(
        json.dumps(
            {
                "schema_version": "daily_run/1.0",
                "status": "COMPLETE",
                "trade_date": trade_date,
                "config_sha256": app_config_sha256(app),
                "portfolio": {
                    "portfolio_release_sha256": sha256_file(rel_path),
                    "portfolio_approval_sha256": sha256_file(ap_path),
                },
            }
        ),
        encoding="utf-8",
    )
    # Create a paper session whose manifest claims COMPLETE but references a missing file!
    session_dir = root / "paper" / app.daily.portfolio_book / "sessions" / f"trade_date={trade_date}"
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "paper_session/1.0",
                "status": "COMPLETE",
                "trade_date": trade_date,
                "book_kind": "FORMAL",
                "artifact_sha256": {"paper_holdings.csv": "d" * 64},
            }
        ),
        encoding="utf-8",
    )

    # Because market_status is UNKNOWN (no trade calendar in tmp_path), if cache is properly invalidated,
    # run_one_day will NOT return cached COMPLETE — it will re-execute and record status=BLOCKED!
    out_manifest = run_one_day(
        app,
        trade_date,
        {},
        portfolio_release_path=rel_path,
        portfolio_approval_path=ap_path,
    )
    updated = json.loads(out_manifest.read_text(encoding="utf-8"))
    assert updated["status"] == "BLOCKED"
