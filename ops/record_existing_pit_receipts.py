#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pyarrow.parquet as pq


RECEIPT_DATASETS = ("gdhs_daily", "fina_indicator", "universe_csi1000_pit")
SHANGHAI = ZoneInfo("Asia/Shanghai")


def _columns(path: Path) -> set[str]:
    return set(pq.ParquetFile(path).schema.names)


def validate_existing_pit_sources(data_root: Path, trade_date: str) -> dict[str, str]:
    date = pd.Timestamp(trade_date).normalize()
    gdhs = data_root / "tushare" / "gdhs_daily_rebuilt.parquet"
    universe = data_root / "tushare" / "index_weight" / "csi1000_pit.parquet"
    fina_files = sorted((data_root / "tushare" / "fina_indicator").glob("*.parquet"))

    required_gdhs = {"stock_code", "trade_date", "source_ann_date", "source_end_date", "gdhs_count_current"}
    if not gdhs.is_file() or not required_gdhs.issubset(_columns(gdhs)):
        raise RuntimeError("GDHS PIT panel is missing or has an invalid schema")
    gdhs_dates = pd.read_parquet(gdhs, columns=["trade_date", "source_ann_date"])
    gdhs_dates["trade_date"] = pd.to_datetime(gdhs_dates["trade_date"], errors="coerce")
    gdhs_dates["source_ann_date"] = pd.to_datetime(gdhs_dates["source_ann_date"], errors="coerce")
    current = gdhs_dates.loc[gdhs_dates["trade_date"].eq(date)]
    if current.empty:
        raise RuntimeError(f"GDHS PIT panel has no rows for {trade_date}")
    if current["source_ann_date"].gt(date).any():
        raise RuntimeError("GDHS PIT panel contains a future announcement")

    required_universe = {"snapshot_date", "stock_code", "weight"}
    if not universe.is_file() or not required_universe.issubset(_columns(universe)):
        raise RuntimeError("CSI1000 PIT universe is missing or has an invalid schema")
    snapshots = pd.read_parquet(universe, columns=["snapshot_date"])
    snapshots["snapshot_date"] = pd.to_datetime(snapshots["snapshot_date"], errors="coerce")
    eligible = snapshots.loc[snapshots["snapshot_date"].le(date), "snapshot_date"].dropna()
    if eligible.empty:
        raise RuntimeError(f"CSI1000 PIT universe has no snapshot on or before {trade_date}")

    required_fina = {"stock_code", "pub_date", "stat_date"}
    if not fina_files or not any(required_fina.issubset(_columns(path)) for path in fina_files):
        raise RuntimeError("financial indicator PIT cache is missing or has an invalid schema")

    return {
        "gdhs_daily": f"rows_for_trade_date={len(current)}",
        "fina_indicator": f"parquet_files={len(fina_files)}",
        "universe_csi1000_pit": f"latest_snapshot={eligible.max().date()}",
    }


def record_receipts(data_root: Path, trade_date: str, *, now: datetime | None = None) -> dict[str, object]:
    now = now or datetime.now(SHANGHAI)
    if now.tzinfo is None:
        now = now.replace(tzinfo=SHANGHAI)
    local_now = now.astimezone(SHANGHAI)
    if local_now.date() != pd.Timestamp(trade_date).date() or local_now.hour < 15:
        raise RuntimeError("PIT receipts may only be recorded after 15:00 CST on the same trade date")

    evidence = validate_existing_pit_sources(data_root, trade_date)
    receipt_path = data_root / "source_publish_times.json"
    payload: dict[str, object] = {}
    if receipt_path.exists():
        try:
            payload = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"invalid publication receipt file: {receipt_path}") from exc
    observed_at = local_now.isoformat()
    payload.update({dataset: observed_at for dataset in RECEIPT_DATASETS})
    payload["_existing_pit_evidence"] = {
        "trade_date": trade_date,
        "observed_at": observed_at,
        "datasets": evidence,
    }
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{receipt_path.name}.", dir=receipt_path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
        os.replace(temporary, receipt_path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return payload["_existing_pit_evidence"]


def main() -> int:
    parser = argparse.ArgumentParser(description="Record after-close observation receipts for validated local PIT sources")
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--trade-date", required=True)
    args = parser.parse_args()
    evidence = record_receipts(args.data_root.expanduser().resolve(), args.trade_date)
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
