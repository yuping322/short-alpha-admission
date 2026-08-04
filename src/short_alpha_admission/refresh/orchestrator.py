from __future__ import annotations

import json
import os
import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from .normalize import normalize
from .publish import commit_staged_publications, publish_dataset, sha256
from .sources import DailySource, fetched_at_utc
from .validate import validate
from .receipts import append_receipt, receipt_file_lock
from ..infrastructure.paths import canonical_output_root


CORE_DATASETS = (
    "trade_calendar", "stock_daily", "stk_limit", "daily_basic", "moneyflow",
    "benchmark_csi1000", "lhb_detail_summary",
)
# Industry membership is a slow-moving PIT mapping.  The provider carries the
# latest known mapping forward with its effective date, so it is deliberately
# not a daily source gate.  PCR and E5c are true daily paper inputs.
EXTENDED_DATASETS = ("option_pcr", "e5c_factor_cache")
EVENT_DATASETS = {"lhb_detail_summary"}


@dataclass(frozen=True)
class RefreshResult:
    trade_date: str
    status: str
    output_dir: Path
    source_status: pd.DataFrame


class DailyRefresh:
    """Refresh a date as an auditable release with per-sleeve event isolation."""

    def __init__(self, root: Path, source: DailySource, output_root: Path | None = None) -> None:
        self.root = Path(root)
        self.data_root = self.root / "data"
        self.source = source
        # Keep mutable operational receipts separate from immutable,
        # profile-aware releases published by data_release.py.
        self.output_root = output_root or canonical_output_root(self.root) / "daily_refresh_runs"

    @staticmethod
    def _write_json_atomic(path: Path, payload: dict[str, object]) -> None:
        temporary = path.with_suffix(path.suffix + ".writing")
        temporary.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        os.replace(temporary, path)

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
                prior = json.loads(prior_manifest.read_text(encoding="utf-8"))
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
                    shutil.copy2(progress, attempts / f"publish_progress_{stamp}.json")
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
                normalized = normalize(dataset_id, raw)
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
                normalized.to_parquet(stage / f"{dataset_id}.parquet", index=False)
                check = validate(dataset_id, normalized, date)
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
                             "staged_sha256": sha256(stage / f"{dataset_id}.parquet")})
            except Exception as exc:
                rows.append({"dataset_id": dataset_id, "status": "BLOCK", "reason": f"fetch_error:{type(exc).__name__}",
                             "row_count": 0, "symbol_count": 0, "started_at": started,
                             "finished_at": fetched_at_utc(), "staged_sha256": None})
        board = pd.DataFrame(rows)
        # Some vendor calendar endpoints are published later than the daily
        # market tables.  A non-empty all-market daily response is direct
        # evidence that T was open, so it may repair only that one calendar row.
        # The provenance remains explicit; a missing stock response never gets
        # this fallback.
        calendar_row = board.index[board.dataset_id.eq("trade_calendar") & board.status.eq("BLOCK")]
        stock_ready = not staged.get("stock_daily", pd.DataFrame()).empty
        if len(calendar_row) and stock_ready:
            existing_path = self.data_root / "tushare" / "trade_cal" / "all.parquet"
            previous = pd.NaT
            if existing_path.exists():
                existing = pd.read_parquet(existing_path)
                if {"trade_date", "is_open"}.issubset(existing.columns):
                    existing["trade_date"] = pd.to_datetime(existing["trade_date"], errors="coerce")
                    opens = pd.to_datetime(existing.loc[pd.to_numeric(existing.is_open, errors="coerce").eq(1), "trade_date"], errors="coerce")
                    previous = opens[opens.lt(pd.Timestamp(date))].max()
            if pd.isna(previous):
                previous = pd.Timestamp(date) - pd.offsets.BDay(1)
            derived = pd.DataFrame({"exchange": ["SSE"], "trade_date": [pd.Timestamp(date)],
                                    "is_open": [1], "pretrade_date": [previous]})
            if existing_path.exists() and {"exchange", "trade_date", "is_open"}.issubset(existing.columns):
                horizon = pd.Timestamp(date) + pd.Timedelta(days=21)
                future = existing.loc[
                    existing["trade_date"].gt(pd.Timestamp(date)) & existing["trade_date"].le(horizon),
                    [column for column in derived.columns if column in existing.columns],
                ]
                derived = pd.concat([derived, future], ignore_index=True).drop_duplicates(
                    ["exchange", "trade_date"], keep="last"
                )
            staged["trade_calendar"] = derived
            derived.to_parquet(stage / "trade_calendar.parquet", index=False)
            check = validate("trade_calendar", derived, date)
            row = calendar_row[0]
            board.loc[row, ["status", "reason", "row_count", "symbol_count", "staged_sha256"]] = [
                check.status,
                "derived_open_from_stock_daily" if check.status == "PASS" else check.reason,
                check.row_count, check.symbol_count,
                sha256(stage / "trade_calendar.parquet"),
            ]
        # Sparse event feeds have their own paper sleeve gate.  Their failure
        # must be visible and must block that sleeve, but must not prevent
        # unrelated, healthy datasets from being atomically published.
        hard_blocks = board.status.eq("BLOCK") & ~board.dataset_id.isin(EVENT_DATASETS)
        ready = not hard_blocks.any()
        published: dict[str, list[dict[str, object]]] = {}
        if ready and publish:
            publish_stage = stage / "publish"
            for dataset_id, frame in staged.items():
                published[dataset_id] = publish_dataset(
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
                        existing_receipts = json.loads(receipt_path.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                        existing_receipts = {}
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
        board.to_csv(out / "source_status.csv", index=False)
        coverage = board[["dataset_id", "row_count", "symbol_count", "status", "reason"]]
        coverage.to_csv(out / "coverage.csv", index=False)
        manifest = {
            "schema_version": "daily_refresh/1.1", "trade_date": date, "status": status,
            "source_id": self.source.source_id, "created_at": datetime.now(timezone.utc).isoformat(),
            "publish_requested": publish, "published": published,
            "attempt_id": attempt_id,
            "source_status": board.to_dict(orient="records"),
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
