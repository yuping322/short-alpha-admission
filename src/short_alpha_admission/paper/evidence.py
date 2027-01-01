from __future__ import annotations

"""Evidence classification for immutable paper-trading sessions."""

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from short_alpha_admission.infrastructure.dates import SHANGHAI_TZ

import pandas as pd

from short_alpha_admission.infrastructure.files import sha256_file
from short_alpha_admission.artifacts import write_json


SHANGHAI = SHANGHAI_TZ
SAME_DAY_FORWARD = "same_day_forward"
HISTORICAL_CATCHUP = "historical_catchup"
UNCLASSIFIED = "unclassified"
REHEARSAL = "rehearsal"
SESSION_ARTIFACTS = (
    "data_health.parquet",
    "strategy_status.csv",
    "signals.parquet",
    "planned_orders.parquet",
    "fills.parquet",
    "holdings.parquet",
    "daily_pnl.parquet",
    "portfolio_daily_pnl.parquet",
    "deviation_summary.csv",
)
FORWARD_CONTEXT_ARTIFACTS = (
    "regime_snapshot.json",
    "activation_candidate_plan.csv",
    "regime_check_manifest.json",
)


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
        if observed.tzinfo is None:
            return UNCLASSIFIED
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
    if not isinstance(payload, dict):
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
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return UNCLASSIFIED
    if not isinstance(payload, dict):
        return UNCLASSIFIED
    explicit = str(payload.get("evidence_class", ""))
    # Historical labels may disqualify a session, never promote a replay.
    for label in (explicit, sidecar):
        if label in {HISTORICAL_CATCHUP, REHEARSAL, UNCLASSIFIED}:
            return label
        if label and label != SAME_DAY_FORWARD:
            return UNCLASSIFIED
    trade_date = str(payload.get("trade_date") or session.name.removeprefix("trade_date="))[:10]
    return evidence_class_for_timestamp(
        trade_date,
        payload.get("created_at"),
        book_kind=str(payload.get("book_kind", "FORWARD")),
    )


def classify_book(book: Path, *, write_sidecars: bool = False) -> dict[str, object]:
    """Classify immutable sessions without exposing a standalone ops command."""
    counts: dict[str, int] = {}
    rows: list[dict[str, str]] = []
    sessions_dir = Path(book) / "sessions"
    sessions = sorted(sessions_dir.glob("trade_date=*") if sessions_dir.exists() else [])
    for session in sessions:
        value = session_evidence_class(session)
        counts[value] = counts.get(value, 0) + 1
        manifest = session / "manifest.json"
        if write_sidecars and manifest.is_file():
            write_json(session / "evidence_classification.json", {
                "schema_version": "paper_session_evidence/1.0",
                "trade_date": session.name.removeprefix("trade_date=")[:10],
                "evidence_class": value,
                "session_manifest_sha256": sha256_file(manifest),
                "classified_at": datetime.now(timezone.utc).isoformat(),
                "classification_basis": "manifest_created_at_vs_trade_date",
            })
        rows.append({"session": session.name, "evidence_class": value})
    return {
        "book": Path(book).name,
        "session_count": len(sessions),
        "evidence_class_counts": counts,
        "sessions": rows,
    }


def session_artifact_issues(
    session: Path,
    manifest: dict,
    *,
    require_forward_context: bool,
) -> list[dict[str, object]]:
    """Return integrity failures for every required and declared artifact."""
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, dict):
        return [{"reason": "invalid_artifact_hashes"}]

    required = list(SESSION_ARTIFACTS)
    if require_forward_context:
        required.extend(FORWARD_CONTEXT_ARTIFACTS)
    if not artifacts:
        return [{"reason": "missing_artifact_hashes", "artifacts": required}]
    issues: list[dict[str, object]] = []
    missing_hashes = [name for name in required if name not in artifacts]
    if missing_hashes:
        issues.append({"reason": "missing_artifact_hashes", "artifacts": missing_hashes})

    session_root = session.resolve()
    for raw_name, expected in artifacts.items():
        if (
            not isinstance(raw_name, str)
            or not raw_name
            or not isinstance(expected, str)
            or re.fullmatch(r"[0-9a-f]{64}", expected) is None
        ):
            issues.append({"reason": "invalid_artifact_entry", "artifact": str(raw_name)})
            continue
        artifact = (session / raw_name).resolve()
        try:
            artifact.relative_to(session_root)
        except ValueError:
            issues.append({"reason": "artifact_path_outside_session", "artifact": raw_name})
            continue
        if not artifact.is_file():
            issues.append({"reason": "missing_manifest_artifact", "artifact": raw_name})
        elif sha256_file(artifact) != expected:
            issues.append({"reason": "artifact_hash_mismatch", "artifact": raw_name})
    actual_files = {
        str(path.relative_to(session))
        for path in session.rglob("*")
        if path.is_file()
        and path.name not in {"manifest.json", "paper_report.html", "evidence_classification.json"}
        and "__pycache__" not in path.parts
    }
    undeclared = sorted(actual_files - set(artifacts))
    if undeclared:
        issues.append({"reason": "unhashed_session_artifacts", "artifacts": undeclared})
    if require_forward_context:
        raw_regime_manifest = (session / "regime_check_manifest.json").resolve()
        regime_manifest: Path | None = raw_regime_manifest
        try:
            raw_regime_manifest.relative_to(session_root)
        except ValueError:
            regime_manifest = None
        if regime_manifest is not None and regime_manifest.is_file():
            try:
                regime_payload = json.loads(regime_manifest.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                issues.append({"reason": "invalid_regime_manifest"})
            else:
                if not isinstance(regime_payload, dict):
                    issues.append({"reason": "invalid_regime_manifest"})
                elif regime_payload.get("status") == "BLOCK":
                    issues.append({"reason": "regime_data_blocked"})
    return issues


def is_qualifying_forward_session(session: Path) -> bool:
    manifest_path = session / "manifest.json"
    if not manifest_path.is_file():
        return False
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(payload, dict):
        return False
    session_date = session.name.removeprefix("trade_date=")[:10]
    manifest_date = str(payload.get("trade_date", ""))[:10]
    return bool(
        str(payload.get("book_kind", "")).upper() == "FORWARD"
        and payload.get("status") == "COMPLETE"
        and manifest_date == session_date
        and session_evidence_class(session) == SAME_DAY_FORWARD
        and not session_artifact_issues(
            session,
            payload,
            require_forward_context=True,
        )
    )


def forward_evidence_table(book_dir: Path) -> pd.DataFrame:
    """Count qualifying forward-paper sessions independently per strategy."""
    columns = ["strategy_id", "complete_sessions"]
    sessions_dir = Path(book_dir) / "sessions"
    if not sessions_dir.exists():
        return pd.DataFrame(columns=columns)

    counts: dict[str, int] = {}
    for session in sorted(sessions_dir.glob("trade_date=*")):
        if not is_qualifying_forward_session(session):
            continue
        try:
            statuses = pd.read_csv(session / "strategy_status.csv")
        except (OSError, pd.errors.ParserError, pd.errors.EmptyDataError):
            continue
        if not {"strategy_id", "status"}.issubset(statuses.columns):
            continue
        statuses = statuses.dropna(subset=["strategy_id"]).copy()
        statuses["strategy_id"] = statuses["strategy_id"].astype(str)
        for strategy_id in statuses["strategy_id"].unique():
            counts.setdefault(strategy_id, 0)
        completed = statuses[statuses["status"].isin({"READY", "NO_SIGNAL"})]
        for strategy_id in completed["strategy_id"].unique():
            counts[strategy_id] += 1

    return pd.DataFrame(
        [
            {"strategy_id": strategy_id, "complete_sessions": count}
            for strategy_id, count in sorted(counts.items())
        ],
        columns=columns,
    )


def session_receipt(session: Path) -> dict:
    """Export per-strategy evidence without changing closed session artifacts."""
    path = session / "manifest.json"
    digest = sha256_file(path)
    manifest = json.loads(path.read_bytes())
    rows = []
    status = session / "strategy_status.csv"
    if status.exists():
        try:
            data = pd.read_csv(status, dtype=str, keep_default_na=False)
        except pd.errors.EmptyDataError:
            data = pd.DataFrame()
        if "strategy_id" in data:
            for row in data.to_dict("records"):
                rows.append({k: row.get(k, "") for k in (
                    "strategy_id", "strategy_version", "status", "run_state", "reason"
                )})
    verified = is_qualifying_forward_session(session)
    if digest != sha256_file(path):
        raise ValueError("Session changed while checking eligibility")
    return {
        "date": session.name.removeprefix("trade_date=")[:10],
        "manifest_sha256": digest,
        "book_kind": manifest.get("book_kind"),
        "status": manifest.get("status"),
        "evidence_class": session_evidence_class(session),
        "qualifying": verified,
        "strategies": rows,
    }
