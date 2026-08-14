from __future__ import annotations

"""Evidence classification for immutable paper-trading sessions."""

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from short_alpha_admission.infrastructure.files import sha256_file


SHANGHAI = ZoneInfo("Asia/Shanghai")
SAME_DAY_FORWARD = "same_day_forward"
HISTORICAL_CATCHUP = "historical_catchup"
UNCLASSIFIED = "unclassified"
REHEARSAL = "rehearsal"


def evidence_class_for_timestamp(
    trade_date: str,
    created_at: str | datetime | None,
    *,
    book_kind: str = "FORWARD",
) -> str:
    if str(book_kind).upper() != "FORWARD":
        return REHEARSAL
    if not created_at:
        return UNCLASSIFIED
    try:
        observed = pd.Timestamp(created_at)
        if pd.isna(observed):
            return UNCLASSIFIED
        if observed.tzinfo is not None:
            observed = observed.tz_convert(SHANGHAI)
        observed_date = observed.date()
        expected_date = pd.Timestamp(trade_date).date()
    except (TypeError, ValueError):
        return UNCLASSIFIED
    return SAME_DAY_FORWARD if observed_date == expected_date else HISTORICAL_CATCHUP


def _classification_sidecar(session: Path, manifest: Path) -> str | None:
    path = session / "evidence_classification.json"
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if payload.get("session_manifest_sha256") != sha256_file(manifest):
        return None
    value = str(payload.get("evidence_class", ""))
    return value if value in {SAME_DAY_FORWARD, HISTORICAL_CATCHUP, REHEARSAL, UNCLASSIFIED} else None


def session_evidence_class(session: Path) -> str:
    manifest_path = session / "manifest.json"
    if not manifest_path.is_file():
        return UNCLASSIFIED
    sidecar = _classification_sidecar(session, manifest_path)
    if sidecar:
        return sidecar
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return UNCLASSIFIED
    explicit = str(payload.get("evidence_class", ""))
    if explicit in {SAME_DAY_FORWARD, HISTORICAL_CATCHUP, REHEARSAL, UNCLASSIFIED}:
        return explicit
    trade_date = str(payload.get("trade_date") or session.name.removeprefix("trade_date="))[:10]
    return evidence_class_for_timestamp(
        trade_date,
        payload.get("created_at"),
        book_kind=str(payload.get("book_kind", "FORWARD")),
    )


def is_qualifying_forward_session(session: Path) -> bool:
    manifest_path = session / "manifest.json"
    if not manifest_path.is_file():
        return False
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return (
        str(payload.get("book_kind", "")).upper() == "FORWARD"
        and payload.get("status") == "COMPLETE"
        and session_evidence_class(session) == SAME_DAY_FORWARD
    )
