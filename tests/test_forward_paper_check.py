from pathlib import Path
import json
import sys

import pandas as pd

import ops.forward_paper_check as forward_check
from ops.alert_state import supersede_open_alerts
from ops.forward_paper_check import (
    _session_integrity,
    build_book_status,
    build_report,
    daily_zero_signal_streak,
    main,
)
from short_alpha_admission.infrastructure.files import sha256_file
from short_alpha_admission.paper.book import release_manifest
from short_alpha_admission.paper.evidence import SESSION_ARTIFACTS


def test_forward_paper_check_reports_lot_rejections_and_active_usage(tmp_path: Path) -> None:
    session = tmp_path / "sessions" / "trade_date=2026-07-21"
    session.mkdir(parents=True)
    pd.DataFrame([
        {"execution_status": "REJECTED", "reject_reason": "LOT_TOO_SMALL", "run_state": "ACTIVE", "requested_notional": 500_000.0, "filled_notional": 0.0},
        {"execution_status": "FILLED", "reject_reason": "", "run_state": "ACTIVE", "requested_notional": 500_000.0, "filled_notional": 500_000.0},
        {"execution_status": "FILLED", "reject_reason": "", "run_state": "SHADOW", "requested_notional": 100_000.0, "filled_notional": 100_000.0},
    ]).to_parquet(session / "fills.parquet", index=False)
    pd.DataFrame([{"net_return": 0.01}]).to_parquet(session / "portfolio_daily_pnl.parquet", index=False)
    pd.DataFrame([{"strategy_id": "e5c", "status": "READY"}]).to_csv(session / "strategy_status.csv", index=False)

    report = build_report(session, 10_000_000.0)

    assert report["lot_too_small_count"] == 1
    assert report["lot_too_small_ratio"] == 1 / 3
    assert report["active_lot_too_small_count"] == 1
    assert report["shadow_lot_too_small_count"] == 0
    assert report["portfolio_capital_usage"] == 0.05
    assert report["active_fill_ratio"] == 0.5
    assert report["shadow_fill_ratio"] == 1.0
    assert report["portfolio_net_return"] == 0.01


def test_forward_paper_check_fill_gate_ignores_paper_price_slippage(tmp_path: Path) -> None:
    session = tmp_path / "sessions" / "trade_date=2026-07-21"
    session.mkdir(parents=True)
    pd.DataFrame([{
        "execution_status": "FILLED", "reject_reason": "", "run_state": "ACTIVE",
        "requested_notional": 10_000.0, "filled_notional": 10_005.0,
        "requested_shares": 1_000.0, "filled_shares": 1_000.0,
        "model_entry_price": 10.0,
    }]).to_parquet(session / "fills.parquet", index=False)

    report = build_report(session, 10_000_000.0)

    assert report["active_fill_ratio"] == 1.0
    assert report["active_notional_fill_ratio"] == 1.0005


def test_forward_paper_check_supports_a_ratio_gate_for_active_lot_rejections(
    tmp_path: Path, monkeypatch
) -> None:
    session = tmp_path / "sessions" / "trade_date=2026-07-21"
    session.mkdir(parents=True)
    fills = [
        {"execution_status": "REJECTED", "reject_reason": "LOT_TOO_SMALL", "run_state": "ACTIVE", "requested_notional": 10_000.0, "filled_notional": 0.0},
    ] + [
        {"execution_status": "FILLED", "reject_reason": "", "run_state": "ACTIVE", "requested_notional": 10_000.0, "filled_notional": 10_000.0}
        for _ in range(29)
    ]
    pd.DataFrame(fills).to_parquet(session / "fills.parquet", index=False)
    monkeypatch.setattr(sys, "argv", [
        "forward_paper_check", "--book", str(tmp_path), "--trade-date", "2026-07-21",
        "--max-active-lot-too-small-ratio", "0.05",
    ])
    assert main() == 0


def test_stale_open_alert_is_superseded_by_a_newer_successful_run(tmp_path: Path) -> None:
    alert = tmp_path / "forward_paper_20260722.json"
    alert.write_text(json.dumps({"status": "OPEN", "trade_date": "2026-07-22"}), encoding="utf-8")

    changed = supersede_open_alerts(tmp_path, "2026-07-23", "/tmp/forward_paper_20260723.log")

    assert changed == [alert]
    payload = json.loads(alert.read_text(encoding="utf-8"))
    assert payload["status"] == "SUPERSEDED"
    assert payload["superseded_by_trade_date"] == "2026-07-23"


def test_forward_paper_book_status_accepts_frozen_book_without_sessions(tmp_path: Path) -> None:
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "src" / "runtime.py").write_text("VERSION = 1\n", encoding="utf-8")
    from short_alpha_admission.artifacts import computation_source_hash, source_tree_hash
    book = tmp_path / "book"
    book.mkdir()
    (book / "book_config.json").write_text(__import__("json").dumps({
        "book_kind": "FORWARD",
        "first_eligible_trade_date": "2026-07-20",
            "runtime_source_sha256": source_tree_hash(project / "src"),
            "computation_source_sha256": computation_source_hash(project / "src"),
        "profile_sha256": "profile",
    }), encoding="utf-8")

    status = build_book_status(book, project)

    assert status["status"] == "READY_NO_SESSIONS"
    assert status["session_count"] == 0
    assert status["runtime_match"] is True
    assert status["activation_policy_match"] is None


def test_release_manifest_is_scoped_to_the_frozen_profile(tmp_path: Path) -> None:
    root = tmp_path / "releases" / "trade_date=2026-07-22"
    formal = root / "profile=formal-hash"
    candidate = root / "profile=candidate-hash"
    formal.mkdir(parents=True)
    candidate.mkdir()
    formal_manifest = {"status": "DATA_READY", "profile_sha256": "formal-hash"}
    candidate_manifest = {"status": "DATA_READY", "profile_sha256": "candidate-hash"}
    formal.joinpath("manifest.json").write_text(__import__("json").dumps(formal_manifest), encoding="utf-8")
    candidate.joinpath("manifest.json").write_text(__import__("json").dumps(candidate_manifest), encoding="utf-8")

    _, selected = release_manifest(tmp_path / "releases", "2026-07-22", "formal-hash")

    assert selected == formal_manifest


def test_release_manifest_does_not_fall_back_to_date_only_receipt(tmp_path: Path) -> None:
    root = tmp_path / "releases" / "trade_date=2026-07-22"
    root.mkdir(parents=True)
    root.joinpath("manifest.json").write_text(
        json.dumps({"status": "DATA_READY", "profile_sha256": "old-shape"}),
        encoding="utf-8",
    )

    digest, selected = release_manifest(tmp_path / "releases", "2026-07-22", "formal-hash")

    assert digest is None
    assert selected is None


def test_forward_paper_book_status_detects_activation_policy_drift(tmp_path: Path) -> None:
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "src" / "runtime.py").write_text("VERSION = 1\n", encoding="utf-8")
    policy = tmp_path / "policy.yaml"
    policy.write_text("policy_version: p1\n", encoding="utf-8")
    from short_alpha_admission.infrastructure.files import sha256_file
    from short_alpha_admission.artifacts import computation_source_hash, source_tree_hash
    book = tmp_path / "book"
    book.mkdir()
    (book / "book_config.json").write_text(__import__("json").dumps({
        "book_kind": "FORWARD",
        "first_eligible_trade_date": "2026-07-20",
            "runtime_source_sha256": source_tree_hash(project / "src"),
            "computation_source_sha256": computation_source_hash(project / "src"),
        "profile_sha256": "profile",
        "activation_policy_path": str(policy),
        "activation_policy_sha256": sha256_file(policy),
    }), encoding="utf-8")

    policy.write_text("policy_version: p2\n", encoding="utf-8")
    status = build_book_status(book, project)

    assert status["status"] == "INVALID_POLICY"
    assert status["activation_policy_match"] is False


def test_forward_paper_book_counts_only_complete_hashed_sessions(tmp_path: Path) -> None:
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "src" / "runtime.py").write_text("VERSION = 1\n", encoding="utf-8")
    book = tmp_path / "book"
    session = book / "sessions" / "trade_date=2026-07-20"
    session.mkdir(parents=True)
    (book / "book_config.json").write_text(__import__("json").dumps({
        "book_kind": "FORWARD",
        "runtime_source_sha256": __import__("short_alpha_admission.artifacts", fromlist=["source_tree_hash"]).source_tree_hash(project / "src"),
        "computation_source_sha256": __import__("short_alpha_admission.artifacts", fromlist=["computation_source_hash"]).computation_source_hash(project / "src"),
    }), encoding="utf-8")
    (session / "manifest.json").write_text(__import__("json").dumps({"status": "COMPLETE", "artifacts": {}}), encoding="utf-8")

    status = build_book_status(book, project)

    assert status["status"] == "INCOMPLETE_SESSIONS"
    assert status["session_count"] == 1
    assert status["complete_session_count"] == 0
    assert status["session_integrity"]["status"] == "NOT_READY"


def test_session_integrity_rejects_deleted_declared_artifact(tmp_path: Path) -> None:
    session = tmp_path / "sessions" / "trade_date=2026-07-20"
    session.mkdir(parents=True)
    for name in (*SESSION_ARTIFACTS, "optional_evidence.csv"):
        (session / name).write_bytes(name.encode())
    artifacts = {
        name: sha256_file(session / name)
        for name in (*SESSION_ARTIFACTS, "optional_evidence.csv")
    }
    (session / "manifest.json").write_text(json.dumps({
        "book_kind": "REHEARSAL", "status": "COMPLETE",
        "trade_date": "2026-07-20", "artifacts": artifacts,
    }), encoding="utf-8")
    (session / "optional_evidence.csv").unlink()

    integrity = _session_integrity(tmp_path, [session], "REHEARSAL")

    assert integrity["status"] == "NOT_READY"
    assert any(
        item["reason"] == "missing_manifest_artifact"
        and item["artifact"] == "optional_evidence.csv"
        for item in integrity["issues"]
    )


def test_book_status_detects_strategy_plugin_source_drift(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    from short_alpha_admission.artifacts import computation_source_hash, source_tree_hash

    book = tmp_path / "book"
    book.mkdir()
    (book / "book_config.json").write_text(json.dumps({
        "book_kind": "FORWARD",
        "strategies": ["alpha"],
        "runtime_source_sha256": source_tree_hash(project / "src"),
        "computation_source_sha256": computation_source_hash(project / "src"),
        "strategy_plugin_source_sha256": {"alpha": "plugin-v1"},
    }), encoding="utf-8")
    monkeypatch.setattr(
        forward_check,
        "strategy_plugin_hashes",
        lambda _project, _strategies: {"alpha": "plugin-v2"},
    )

    status = build_book_status(book, project)

    assert status["status"] == "INVALID_PLUGIN_SOURCE"
    assert status["strategy_plugins_match"] is False


def test_forward_paper_book_does_not_count_partial_session(tmp_path: Path) -> None:
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "src" / "runtime.py").write_text("VERSION = 1\n", encoding="utf-8")
    book = tmp_path / "book"
    session = book / "sessions" / "trade_date=2026-07-20"
    session.mkdir(parents=True)
    from short_alpha_admission.artifacts import source_tree_hash
    (book / "book_config.json").write_text(__import__("json").dumps({
        "book_kind": "REHEARSAL",
        "runtime_source_sha256": source_tree_hash(project / "src"),
    }), encoding="utf-8")
    (session / "manifest.json").write_text(__import__("json").dumps({"status": "PARTIAL", "artifacts": {}}), encoding="utf-8")

    status = build_book_status(book, project)

    assert status["complete_session_count"] == 0
    reasons = {item["reason"] for item in status["session_integrity"]["issues"]}
    assert {"non_complete_session", "missing_artifact_hashes"}.issubset(reasons)


def test_daily_zero_signal_streak_ignores_sparse_event_strategy(tmp_path: Path) -> None:
    for date, expectation in [("2026-07-24", "daily"), ("2026-07-27", "daily"), ("2026-07-28", "event")]:
        session = tmp_path / "sessions" / f"trade_date={date}"
        session.mkdir(parents=True)
        pd.DataFrame([{"status": "NO_SIGNAL", "signal_expectation": expectation}]).to_csv(
            session / "strategy_status.csv", index=False
        )
    assert daily_zero_signal_streak(tmp_path, "2026-07-28") == 0
    assert daily_zero_signal_streak(tmp_path, "2026-07-27") == 2
