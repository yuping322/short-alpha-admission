from __future__ import annotations

import json
from pathlib import Path

from ops.paper_evidence_audit import classify_book
from short_alpha_admission.paper.evidence import (
    HISTORICAL_CATCHUP,
    SAME_DAY_FORWARD,
    is_qualifying_forward_session,
    session_evidence_class,
)


def _session(book: Path, trade_date: str, created_at: str) -> Path:
    session = book / "sessions" / f"trade_date={trade_date}"
    session.mkdir(parents=True)
    (session / "manifest.json").write_text(json.dumps({
        "book_kind": "FORWARD", "status": "COMPLETE", "trade_date": trade_date,
        "created_at": created_at,
    }), encoding="utf-8")
    return session


def test_same_day_and_catchup_are_distinct_evidence(tmp_path: Path) -> None:
    current = _session(tmp_path / "book", "2026-07-27", "2026-07-27T19:00:00+08:00")
    catchup = _session(tmp_path / "book", "2026-07-24", "2026-07-27T10:00:00+08:00")

    assert session_evidence_class(current) == SAME_DAY_FORWARD
    assert session_evidence_class(catchup) == HISTORICAL_CATCHUP
    assert is_qualifying_forward_session(current)
    assert not is_qualifying_forward_session(catchup)


def test_evidence_sidecar_is_bound_to_immutable_manifest(tmp_path: Path) -> None:
    session = _session(tmp_path / "book", "2026-07-24", "2026-07-27T10:00:00+08:00")
    result = classify_book(tmp_path / "book", write_sidecars=True)
    assert result["evidence_class_counts"] == {HISTORICAL_CATCHUP: 1}
    assert (session / "evidence_classification.json").exists()

    manifest = json.loads((session / "manifest.json").read_text(encoding="utf-8"))
    manifest["created_at"] = "2026-07-24T18:00:00+08:00"
    (session / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert session_evidence_class(session) == SAME_DAY_FORWARD
