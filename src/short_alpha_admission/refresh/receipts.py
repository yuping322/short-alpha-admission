from __future__ import annotations

"""Versioned, date-addressable publication receipts."""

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


def load_ledger(payload: object) -> dict[str, Any]:
    """Return a mutable canonical v2 ledger."""
    if payload == {} or payload is None:
        return {"schema_version": SCHEMA_VERSION, "datasets": {}}
    if (
        isinstance(payload, dict)
        and payload.get("schema_version") == SCHEMA_VERSION
        and isinstance(payload.get("datasets"), dict)
    ):
        return deepcopy(payload)
    raise ValueError(f"receipt ledger must use {SCHEMA_VERSION}")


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
        return value.get("artifact_sha256")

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
