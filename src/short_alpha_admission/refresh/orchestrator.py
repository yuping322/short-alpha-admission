from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from short_alpha_admission.infrastructure.files import (
    atomic_copy_file,
    atomic_write_csv,
    atomic_write_parquet,
    atomic_write_text,
    sanitize_json_value,
    sha256_file,
)
from .publish import commit_staged_publications
from .sources import DailySource, fetched_at_utc
from .receipts import append_receipt, receipt_file_lock
from ..infrastructure.paths import canonical_output_root
from ..contracts.data_source import (
    SOURCE_AUTH_FAILED_MESSAGE, SourceAuthenticationError, check_source_auth_error,
)
from ..plugins.data_sources import data_source_catalog


CORE_DATASETS = (
    "trade_calendar", "stock_daily", "stk_limit", "daily_basic", "moneyflow",
    "benchmark_csi1000", "lhb_detail_summary", "option_pcr",
)
# Industry membership is a slow-moving PIT mapping.  The provider carries the
# latest known mapping forward with its effective date, so it is deliberately
# not a daily source gate. PCR is a daily paper input.
EXTENDED_DATASETS = ("benchmark_zz500", "industry_pit", "repurchase")
EVENT_DATASETS = {"lhb_detail_summary", "repurchase"}


@dataclass(frozen=True)
class RefreshResult:
    trade_date: str
    status: str
    output_dir: Path
    source_status: pd.DataFrame


class DailyRefresh:
    """Refresh a date as an auditable release with per-sleeve event isolation."""

    def __init__(
        self,
        root: Path,
        source: DailySource,
        output_root: Path | None = None,
        *,
        catalog=None,
        data_root: Path | None = None,
    ) -> None:
        self.root = Path(root)
        # ``SAA_DATA_ROOT`` may point at a shared cache whose directory name is
        # not literally ``data``.  Keep the historical root/data default for
        # callers that do not supply an explicit location, while allowing the
        # refresh command to publish into the exact configured cache.
        self.data_root = Path(data_root) if data_root is not None else self.root / "data"
        self.source = source
        self.catalog = catalog or data_source_catalog()
        # Keep mutable operational receipts separate from immutable,
        # profile-aware releases published by data_release.py.
        self.output_root = output_root or canonical_output_root(self.root) / "daily_refresh_runs"

    @staticmethod
    def _write_json_atomic(path: Path, payload: dict[str, object]) -> None:
        atomic_write_text(path, json.dumps(payload, indent=2, default=str, allow_nan=False))

    def run(self, trade_date: str, *, datasets: tuple[str, ...] = CORE_DATASETS, publish: bool = True) -> RefreshResult:
        date = pd.Timestamp(trade_date).strftime("%Y-%m-%d")
        # Preparation reads the canonical cache as well as publication
        # changing it.  Serialise the whole same-date attempt, not only the
        # final receipt write, so a second refresh cannot publish against a
        # stale pre-commit snapshot from the first one.
        run_lock = self.data_root / ".locks" / f"daily_refresh.trade_date={date}"
        with receipt_file_lock(run_lock):
            return self._run_locked(date, datasets=datasets, publish=publish)

    def _run_locked(self, date: str, *, datasets: tuple[str, ...], publish: bool) -> RefreshResult:
        attempt_id = f"refresh-{date}-{uuid.uuid4().hex}"
        out = self.output_root / f"trade_date={date}"
        # Multiple recovery paths may refresh the same date.  Every attempt
        # needs a private staging tree; publication itself is serialized below.
        stage = self.data_root / ".staging" / "daily_refresh" / f"trade_date={date}" / attempt_id
        out.mkdir(parents=True, exist_ok=True)
        stage.mkdir(parents=True, exist_ok=True)
        stage_setter = getattr(self.source, "set_stage_path", None)
        if callable(stage_setter):
            stage_setter(stage)
        prior_manifest = out / "manifest.json"
        if prior_manifest.exists():
            try:
                loaded_prior = json.loads(prior_manifest.read_text(encoding="utf-8"))
                prior = loaded_prior if isinstance(loaded_prior, dict) else {}
            except (OSError, json.JSONDecodeError):
                prior = {}
            if prior.get("status") in {"RUNNING", "PUBLISHING", "PREPARING", "COMMITTING"}:
                interrupted_at = datetime.now(timezone.utc).isoformat()
                prior.update({"status": "INTERRUPTED", "interrupted_at": interrupted_at})
                attempts = out / "attempts"
                attempts.mkdir(parents=True, exist_ok=True)
                stamp = interrupted_at.replace(":", "").replace("-", "").replace("+", "_")
                archived = attempts / f"interrupted_{stamp}.json"
                self._write_json_atomic(archived, prior)
                progress = out / "publish_progress.json"
                if progress.exists():
                    atomic_copy_file(progress, attempts / f"publish_progress_{stamp}.json")
        self._write_json_atomic(out / "manifest.json", {
            "schema_version": "daily_refresh/1.1", "trade_date": date,
            "status": "RUNNING", "source_id": self.source.source_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "publish_requested": publish, "published": {},
        })
        rows: list[dict[str, object]] = []
        staged: dict[str, pd.DataFrame] = {}
        for dataset_id in datasets:
            started = fetched_at_utc()
            try:
                raw = self.source.fetch(dataset_id, date)
                normalized = self.catalog.normalize(dataset_id, raw)
                if dataset_id in EVENT_DATASETS:
                    # Keep source lineage with every event row.  This is set
                    # before the staging hash is calculated so the receipt and
                    # the parquet artifact can be reconciled exactly.
                    normalized = normalized.copy()
                    normalized["source_download_batch"] = f"{self.source.source_id}:{date}:{attempt_id}"
                    normalized["source_attempt_id"] = attempt_id
                    payload_columns = [
                        column for column in normalized.columns
                        if column not in {"source_download_batch", "source_attempt_id", "source_payload_sha256"}
                    ]
                    fingerprint = pd.util.hash_pandas_object(
                        normalized[payload_columns], index=False
                    ).values.tobytes()
                    import hashlib
                    normalized["source_payload_sha256"] = hashlib.sha256(fingerprint).hexdigest()
                atomic_write_parquet(normalized, stage / f"{dataset_id}.parquet")
                check = self.catalog.validate(dataset_id, normalized, date)
                # A confirmed empty event response is authoritative too.  Keep
                # its canonical zero-row schema so publication can replace an
                # older same-day overlay with an explicit empty tombstone.  A
                # BLOCK response is never staged: retaining the last known
                # cache plus a stale receipt makes the paper sleeve fail closed
                # without fabricating a successful empty observation.
                if check.status in {"PASS", "WARN"}:
                    staged[dataset_id] = normalized
                rows.append({"dataset_id": dataset_id, "status": check.status, "reason": check.reason,
                             "row_count": check.row_count, "symbol_count": check.symbol_count,
                             "started_at": started, "finished_at": fetched_at_utc(),
                             "staged_sha256": sha256_file(stage / f"{dataset_id}.parquet")})
            except ModuleNotFoundError:
                raise
            except Exception as exc:
                try:
                    check_source_auth_error(exc)
                except SourceAuthenticationError:
                    rows.append({
                        "dataset_id": dataset_id, "status": "BLOCK",
                        "reason": "SOURCE_AUTH_FAILED",
                        "row_count": 0, "symbol_count": 0, "started_at": started,
                        "finished_at": fetched_at_utc(), "staged_sha256": None,
                    })
                    board = pd.DataFrame(rows)
                    board["published"] = False
                    atomic_write_csv(board, out / "source_status.csv")
                    atomic_write_csv(
                        board[["dataset_id", "row_count", "symbol_count", "status", "reason"]],
                        out / "coverage.csv",
                    )
                    self._write_json_atomic(out / "manifest.json", {
                        "schema_version": "daily_refresh/1.1", "trade_date": date,
                        "status": "DATA_BLOCKED", "source_id": self.source.source_id,
                        "created_at": datetime.now(timezone.utc).isoformat(),
                        "publish_requested": publish, "published": {},
                        "attempt_id": attempt_id,
                        "error": SOURCE_AUTH_FAILED_MESSAGE,
                        "source_status": sanitize_json_value(board.to_dict(orient="records")),
                    })
                    raise
                rows.append({"dataset_id": dataset_id, "status": "BLOCK", "reason": f"fetch_error:{type(exc).__name__}",
                             "row_count": 0, "symbol_count": 0, "started_at": started,
                             "finished_at": fetched_at_utc(), "staged_sha256": None})
        board = pd.DataFrame(rows)
        # Sparse event feeds have their own paper sleeve gate.  Their failure
        # must be visible and must block that sleeve, but must not prevent
        # unrelated, healthy datasets from being atomically published.
        hard_blocks = board.status.eq("BLOCK") & ~board.dataset_id.isin(EVENT_DATASETS)
        ready = not hard_blocks.any()
        published: dict[str, list[dict[str, object]]] = {}
        if ready and publish:
            publish_stage = stage / "publish"
            for dataset_id, frame in staged.items():
                published[dataset_id] = self.catalog.publish_dataset(
                    self.data_root, dataset_id, frame, stage_root=publish_stage,
                    trade_date=date,
                )
                # No canonical target is visible during preparation.
                self._write_json_atomic(out / "publish_progress.json", {
                    "schema_version": "daily_refresh_publish_progress/1.0",
                    "trade_date": date, "status": "PREPARING",
                    "published": published,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                })
            self._write_json_atomic(out / "publish_progress.json", {
                "schema_version": "daily_refresh_publish_progress/1.0",
                "trade_date": date, "status": "COMMITTING",
                "published": published,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            })
            receipt_path = self.data_root / "source_publish_times.json"
            with receipt_file_lock(receipt_path):
                commit_staged_publications(self.data_root, publish_stage)
                # The local provider deliberately refuses to treat a file
                # mtime as point-in-time evidence.  Record this successful,
                # post-close release while holding the same lock as the
                # publication so concurrent refreshes cannot lose receipts.
                published_at = datetime.now(timezone.utc).isoformat()
                existing_receipts: dict[str, object] = {}
                if receipt_path.exists():
                    try:
                        parsed_receipts = json.loads(receipt_path.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError) as exc:
                        raise RuntimeError(
                            f"Corrupt or unreadable source publication receipt ledger: {receipt_path}"
                        ) from exc
                    if not isinstance(parsed_receipts, dict):
                        raise RuntimeError(
                            f"Invalid source publication receipt ledger (expected JSON object): {receipt_path}"
                        )
                    existing_receipts = parsed_receipts
                # A source may be successfully queried yet legitimately
                # return no event rows.  Keep that observation separate from
                # the parquet publication so a downstream event strategy can
                # distinguish a quiet day from a stale or failed feed.
                confirmed = board.loc[board.status.isin(["PASS", "WARN"])]
                for row in confirmed.itertuples(index=False):
                    dataset_id = str(row.dataset_id)
                    artifacts = published.get(dataset_id, [])
                    receipt = {
                        "published_at": published_at,
                        "trade_date": date,
                        "status": str(row.status),
                        "row_count": int(row.row_count),
                        "symbol_count": int(row.symbol_count),
                        "attempt_id": attempt_id,
                        "source_id": self.source.source_id,
                        "artifact_sha256": row.staged_sha256,
                        "published_artifacts": artifacts,
                    }
                    existing_receipts = append_receipt(existing_receipts, dataset_id, receipt)
                self._write_json_atomic(receipt_path, existing_receipts)
        status = "DATA_READY" if ready else "DATA_BLOCKED"
        board["published"] = board["dataset_id"].isin(published) if ready and publish else False
        atomic_write_csv(board, out / "source_status.csv")
        coverage = board[["dataset_id", "row_count", "symbol_count", "status", "reason"]]
        atomic_write_csv(coverage, out / "coverage.csv")
        manifest = {
            "schema_version": "daily_refresh/1.1", "trade_date": date, "status": status,
            "source_id": self.source.source_id, "created_at": datetime.now(timezone.utc).isoformat(),
            "publish_requested": publish, "published": published,
            "attempt_id": attempt_id,
            "source_status": sanitize_json_value(board.to_dict(orient="records")),
        }
        self._write_json_atomic(out / "manifest.json", manifest)
        if (out / "publish_progress.json").exists():
            self._write_json_atomic(out / "publish_progress.json", {
                "schema_version": "daily_refresh_publish_progress/1.0",
                "trade_date": date, "status": "COMPLETE" if ready else "BLOCKED",
                "published": published,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            })
        return RefreshResult(date, status, out, board)
