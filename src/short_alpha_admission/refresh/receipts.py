from __future__ import annotations

"""Versioned, date-addressable publication receipts.

The original receipt file was a flat ``dataset -> latest receipt`` mapping.
That is insufficient for a point-in-time event feed: a backfill for one date
can otherwise erase evidence for another date.  This module accepts the old
format while writing the append-only v2 ledger.
"""

from copy import deepcopy
from contextlib import contextmanager
import fcntl
from pathlib import Path
from typing import Any


SCHEMA_VERSION = "source_receipts/2.0"


@contextmanager
def receipt_file_lock(receipt_path: Path):
    """Serialize ledger read-modify-write across formal/candidate refreshes."""
    lock_path = receipt_path.with_name(f".{receipt_path.name}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _normalise_legacy(payload: object) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"schema_version": SCHEMA_VERSION, "datasets": {}}
    if payload.get("schema_version") == SCHEMA_VERSION and isinstance(payload.get("datasets"), dict):
        return payload

    datasets: dict[str, Any] = {}
    for dataset_id, value in payload.items():
        if str(dataset_id).startswith("_"):
            continue
        if isinstance(value, dict):
            receipt = deepcopy(value)
        else:
            receipt = {"published_at": value}
        trade_date = str(receipt.get("trade_date", ""))[:10]
        by_date = {trade_date: [receipt]} if trade_date else {}
        datasets[str(dataset_id)] = {"latest": receipt, "by_trade_date": by_date}
    return {"schema_version": SCHEMA_VERSION, "datasets": datasets}


def load_ledger(payload: object) -> dict[str, Any]:
    """Return a mutable v2 ledger, converting a legacy mapping when needed."""
    return deepcopy(_normalise_legacy(payload))


def append_receipt(payload: object, dataset_id: str, receipt: dict[str, Any]) -> dict[str, Any]:
    """Append a receipt without losing evidence for previous trade dates."""
    ledger = load_ledger(payload)
    datasets = ledger.setdefault("datasets", {})
    entry = datasets.setdefault(str(dataset_id), {"latest": None, "by_trade_date": {}})
    trade_date = str(receipt.get("trade_date", ""))[:10]
    if not trade_date:
        raise ValueError("publication receipt requires trade_date")
    item = deepcopy(receipt)
    item["trade_date"] = trade_date
    attempts = entry.setdefault("by_trade_date", {}).setdefault(trade_date, [])
    # An idempotent retry must not multiply an identical publication record.
    def artifact_identity(value: dict[str, Any]) -> Any:
        # ``payload_sha256`` was the old, ambiguous name.  Receipts now keep
        # the actual published artifact hash separate from the raw source
        # payload hash, but must remain idempotent across both schemas.
        return value.get("artifact_sha256") or value.get("payload_sha256") or value.get("source_payload_sha256")

    identity = (item.get("attempt_id"), item.get("published_at"), artifact_identity(item))
    if not any((x.get("attempt_id"), x.get("published_at"), artifact_identity(x)) == identity for x in attempts):
        attempts.append(item)
    entry["latest"] = item
    return ledger


def receipt_for(payload: object, dataset_id: str, trade_date: str | None = None) -> dict[str, Any] | None:
    """Return the latest receipt for a dataset, optionally for an exact date."""
    ledger = load_ledger(payload)
    entry = ledger.get("datasets", {}).get(str(dataset_id))
    if not isinstance(entry, dict):
        return None
    if trade_date is None:
        value = entry.get("latest")
        return deepcopy(value) if isinstance(value, dict) else None
    attempts = entry.get("by_trade_date", {}).get(str(trade_date)[:10], [])
    if not isinstance(attempts, list) or not attempts:
        return None
    value = attempts[-1]
    return deepcopy(value) if isinstance(value, dict) else None
