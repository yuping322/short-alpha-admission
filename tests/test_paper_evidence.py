from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from short_alpha_admission.paper.evidence import (
    FORWARD_CONTEXT_ARTIFACTS,
    HISTORICAL_CATCHUP,
    SAME_DAY_FORWARD,
    SESSION_ARTIFACTS,
    classify_book,
    forward_evidence_table,
    is_qualifying_forward_session,
    session_evidence_class,
)
from short_alpha_admission.infrastructure.files import sha256_file


def _session(book: Path, trade_date: str, created_at: str) -> Path:
    session = book / "sessions" / f"trade_date={trade_date}"
    session.mkdir(parents=True)
    for name in (*SESSION_ARTIFACTS, *FORWARD_CONTEXT_ARTIFACTS):
        path = session / name
        if name == "regime_check_manifest.json":
            path.write_text(json.dumps({"status": "PASS"}), encoding="utf-8")
        else:
            path.write_bytes(name.encode())
    (session / "manifest.json").write_text(json.dumps({
        "book_kind": "FORWARD", "status": "COMPLETE", "trade_date": trade_date,
        "created_at": created_at,
        "artifacts": {
            name: sha256_file(session / name)
            for name in (*SESSION_ARTIFACTS, *FORWARD_CONTEXT_ARTIFACTS)
        },
    }), encoding="utf-8")
    return session


def test_same_day_and_catchup_are_distinct_evidence(tmp_path: Path) -> None:
    current = _session(tmp_path / "book", "2026-07-27", "2026-07-27T19:00:00+08:00")
    catchup = _session(tmp_path / "book", "2026-07-24", "2026-07-27T10:00:00+08:00")

    assert session_evidence_class(current) == SAME_DAY_FORWARD
    assert session_evidence_class(catchup) == HISTORICAL_CATCHUP
    assert is_qualifying_forward_session(current)
    assert not is_qualifying_forward_session(catchup)


def test_missing_declared_artifact_cannot_qualify(tmp_path: Path) -> None:
    session = _session(
        tmp_path / "book",
        "2026-07-27",
        "2026-07-27T19:00:00+08:00",
    )
    (session / "fills.parquet").unlink()

    assert not is_qualifying_forward_session(session)


def test_forward_evidence_counts_completed_strategy_sessions(tmp_path: Path) -> None:
    first = _session(tmp_path / "book", "2026-07-27", "2026-07-27T19:00:00+08:00")
    second = _session(tmp_path / "book", "2026-07-28", "2026-07-28T19:00:00+08:00")
    for session, rows in (
        (first, [
            {"strategy_id": "alpha", "status": "READY"},
            {"strategy_id": "beta", "status": "FAILED"},
        ]),
        (second, [
            {"strategy_id": "alpha", "status": "NO_SIGNAL"},
            {"strategy_id": "beta", "status": "DATA_BLOCKED"},
        ]),
    ):
        pd.DataFrame(rows).to_csv(session / "strategy_status.csv", index=False)
        manifest = json.loads((session / "manifest.json").read_text(encoding="utf-8"))
        manifest["artifacts"]["strategy_status.csv"] = sha256_file(session / "strategy_status.csv")
        (session / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    evidence = forward_evidence_table(tmp_path / "book").set_index("strategy_id")

    assert evidence.loc["alpha", "complete_sessions"] == 2
    assert evidence.loc["beta", "complete_sessions"] == 0


def test_evidence_sidecar_is_bound_to_immutable_manifest(tmp_path: Path) -> None:
    session = _session(tmp_path / "book", "2026-07-24", "2026-07-27T10:00:00+08:00")
    result = classify_book(tmp_path / "book", write_sidecars=True)
    assert result["evidence_class_counts"] == {HISTORICAL_CATCHUP: 1}
    assert (session / "evidence_classification.json").exists()

    manifest = json.loads((session / "manifest.json").read_text(encoding="utf-8"))
    manifest["created_at"] = "2026-07-24T18:00:00+08:00"
    (session / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert session_evidence_class(session) == SAME_DAY_FORWARD


def test_legacy_labels_cannot_promote_catchup_or_ambiguous_times(tmp_path):
    for i, timestamp in enumerate(("2026-07-24T16:00:00Z", "2026-07-24T18:00", "", "bad")):
        session = _session(tmp_path / str(i), "2026-07-24", timestamp)
        manifest = session / "manifest.json"
        payload = json.loads(manifest.read_text())
        payload["evidence_class"] = SAME_DAY_FORWARD
        manifest.write_text(json.dumps(payload))
        (session / "evidence_classification.json").write_text(json.dumps({
            "evidence_class": SAME_DAY_FORWARD, "session_manifest_sha256": sha256_file(manifest)
        }))
        assert not is_qualifying_forward_session(session)
        assert session_evidence_class(session) != SAME_DAY_FORWARD


def test_receipt_separates_version_and_session_eligibility(tmp_path):
    from short_alpha_admission.paper.evidence import session_receipt

    session = _session(tmp_path, "2026-07-27", "2026-07-27T19:00:00+08:00")
    path = session / "strategy_status.csv"
    path.write_text("strategy_id,strategy_version,status,run_state\ns,1.2,READY,SHADOW\n")
    meta = session / "manifest.json"
    record = json.loads(meta.read_bytes())
    record["artifacts"][path.name] = sha256_file(path)
    meta.write_text(json.dumps(record))
    item = session_receipt(session)
    assert item["qualifying"] and item["strategies"][0]["strategy_version"] == "1.2"
    path.write_bytes(b"changed")
    assert not session_receipt(session)["qualifying"]
