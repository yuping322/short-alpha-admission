"""Append-only SHA256-chained JSONL trial ledger to prevent p-hacking."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Any


class TrialLedger:
    """Append-only JSONL ledger tracking every strategy evaluation trial per family."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def _last_hash(self) -> str:
        if not self.path.exists():
            return "GENESIS"
        last_line = ""
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                stripped = line.strip()
                if stripped:
                    last_line = stripped
        if not last_line:
            return "GENESIS"
        try:
            return str(json.loads(last_line).get("entry_hash", "GENESIS"))
        except json.JSONDecodeError:
            return "GENESIS"

    @staticmethod
    def _compute_hash(payload: dict[str, Any]) -> str:
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def append(
        self,
        *,
        experiment_family: str,
        strategy_id: str,
        config_hash: str,
        lockbox_sharpe: float | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Append one immutable trial record with hash-chain link."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        prev_hash = self._last_hash()
        body: dict[str, Any] = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "experiment_family": str(experiment_family),
            "strategy_id": str(strategy_id),
            "config_hash": str(config_hash),
            "lockbox_sharpe": None if lockbox_sharpe is None else float(lockbox_sharpe),
            "prev_hash": prev_hash,
        }
        if metadata:
            body["metadata"] = metadata
        record = dict(body)
        record["entry_hash"] = self._compute_hash(body)
        line = json.dumps(record, sort_keys=True, ensure_ascii=True) + "\n"
        # Atomic read-append-replace to avoid partial lines on crash
        existing = self.path.read_text(encoding="utf-8") if self.path.exists() else ""
        fd, tmp_path = tempfile.mkstemp(dir=self.path.parent, prefix=".ledger_", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(existing)
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.path)
        finally:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        return record

    def iter_all(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        records: list[dict[str, Any]] = []
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                stripped = line.strip()
                if stripped:
                    records.append(json.loads(stripped))
        return records

    def verify_chain(self) -> bool:
        """Return True iff every entry's SHA256 hash and prev_hash link match."""
        expected_prev = "GENESIS"
        for rec in self.iter_all():
            if rec.get("prev_hash") != expected_prev:
                return False
            body = {k: v for k, v in rec.items() if k != "entry_hash"}
            if self._compute_hash(body) != rec.get("entry_hash"):
                return False
            expected_prev = str(rec["entry_hash"])
        return True

    def count_by_family(self) -> dict[str, int]:
        """Count distinct (strategy_id, config_hash) trials per experiment family."""
        seen: dict[str, set[tuple[str, str]]] = {}
        for rec in self.iter_all():
            fam = str(rec.get("experiment_family") or rec.get("strategy_id") or "")
            if not fam:
                continue
            seen.setdefault(fam, set()).add((str(rec.get("strategy_id", "")), str(rec.get("config_hash", ""))))
        return {fam: len(keys) for fam, keys in seen.items()}


__all__ = ["TrialLedger"]
