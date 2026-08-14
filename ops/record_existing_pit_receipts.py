#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pyarrow.parquet as pq

from short_alpha_admission.refresh.receipts import append_receipt, load_ledger, receipt_file_lock


RECEIPT_DATASETS = ("gdhs_daily", "fina_indicator", "universe_csi1000_pit")
SHANGHAI = ZoneInfo("Asia/Shanghai")


def _columns(path: Path) -> set[str]:
    return set(pq.ParquetFile(path).schema.names)


def validate_existing_pit_sources(
    data_root: Path, trade_date: str, *, require_fresh_raw: bool = False,
) -> dict[str, str]:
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
    raw_receipt = data_root / "tushare" / "gdhs_refresh_receipt.json"
    raw_detail = "raw_refresh_unverified"
    if raw_receipt.is_file():
        try:
            raw_payload = json.loads(raw_receipt.read_text(encoding="utf-8"))
            raw_observed = pd.Timestamp(raw_payload["observed_at"])
            if raw_observed.tzinfo is not None:
                raw_observed = raw_observed.tz_convert(SHANGHAI).tz_localize(None)
            raw_ok = (
                raw_payload.get("status") == "PASS"
                and raw_payload.get("holdernumber_complete") is True
                and raw_payload.get("top10_complete") is True
                and raw_observed.normalize() >= date
            )
            raw_detail = f"raw_observed_at={raw_observed.isoformat()}"
        except (KeyError, ValueError, json.JSONDecodeError):
            raw_ok = False
    else:
        raw_ok = False
    if require_fresh_raw and not raw_ok:
        raise RuntimeError("GDHS raw announcement caches were not freshly and completely observed")

    fina_receipt = data_root / "tushare" / "fina_indicator_refresh_receipt.json"
    fina_raw_detail = "raw_refresh_unverified"
    try:
        fina_payload = json.loads(fina_receipt.read_text(encoding="utf-8"))
        fina_observed = pd.Timestamp(fina_payload["observed_at"])
        if fina_observed.tzinfo is not None:
            fina_observed = fina_observed.tz_convert(SHANGHAI).tz_localize(None)
        fina_raw_ok = (
            fina_payload.get("status") == "PASS"
            and fina_payload.get("complete") is True
            and fina_observed.normalize() >= date
        )
        fina_raw_detail = f"raw_observed_at={fina_observed.isoformat()}"
    except (OSError, KeyError, ValueError, json.JSONDecodeError):
        fina_raw_ok = False
    if require_fresh_raw and not fina_raw_ok:
        raise RuntimeError("financial indicator raw cache was not freshly and completely observed")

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
        "gdhs_daily": f"rows_for_trade_date={len(current)};{raw_detail}",
        "fina_indicator": f"parquet_files={len(fina_files)};{fina_raw_detail}",
        "universe_csi1000_pit": f"latest_snapshot={eligible.max().date()}",
    }


def record_receipts(
    data_root: Path,
    trade_date: str,
    *,
    now: datetime | None = None,
    allow_historical_catchup: bool = False,
) -> dict[str, object]:
    now = now or datetime.now(SHANGHAI)
    if now.tzinfo is None:
        now = now.replace(tzinfo=SHANGHAI)
    local_now = now.astimezone(SHANGHAI)
    trade_day = pd.Timestamp(trade_date).date()
    same_day_observation = local_now.date() == trade_day
    if local_now.date() < trade_day:
        raise RuntimeError("PIT receipts cannot be recorded before the trade date")
    if same_day_observation and local_now.hour < 15:
        raise RuntimeError("PIT receipts may only be recorded after 15:00 CST on the same trade date")
    if not same_day_observation and not allow_historical_catchup:
        raise RuntimeError("PIT receipts may only be recorded after 15:00 CST on the same trade date")

    evidence = validate_existing_pit_sources(
        data_root, trade_date, require_fresh_raw=same_day_observation,
    )
    receipt_path = data_root / "source_publish_times.json"
    payload: dict[str, object] = {}
    observed_at = local_now.isoformat()
    receipt_evidence = {
        "trade_date": trade_date,
        "observed_at": observed_at,
        "same_day_observation": same_day_observation,
        "evidence_class": "same_day_forward" if same_day_observation else "historical_catchup",
        "datasets": evidence,
    }
    evidence_hash = hashlib.sha256(json.dumps(receipt_evidence, sort_keys=True).encode("utf-8")).hexdigest()
    with receipt_file_lock(receipt_path):
        if receipt_path.exists():
            try:
                payload = json.loads(receipt_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise RuntimeError(f"invalid publication receipt file: {receipt_path}") from exc
        payload = load_ledger(payload)
        for dataset in RECEIPT_DATASETS:
            payload = append_receipt(payload, dataset, {
                "trade_date": trade_date,
                "published_at": observed_at,
                "status": "PASS",
                "row_count": None,
                "attempt_id": (
                    f"pit-receipt-{trade_date}"
                    if same_day_observation else f"late-catchup-pit-receipt-{trade_date}"
                ),
                "artifact_sha256": evidence_hash,
                "evidence": evidence.get(dataset),
            })
        payload["pit_evidence"] = receipt_evidence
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
    dated_receipt = data_root / "pit_receipts" / f"trade_date={trade_date}.json"
    dated_receipt.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{dated_receipt.name}.", dir=dated_receipt.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(receipt_evidence, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
        os.replace(temporary, dated_receipt)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return receipt_evidence


def verify_recorded_receipt(data_root: Path, trade_date: str) -> dict[str, object]:
    """Verify same-day PIT evidence before a later catch-up run."""
    path = data_root / "pit_receipts" / f"trade_date={trade_date}.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"historical PIT receipt is missing or invalid: {path}") from exc
    if payload.get("trade_date") != trade_date or set(payload.get("datasets", {})) != set(RECEIPT_DATASETS):
        raise RuntimeError(f"historical PIT receipt is incomplete: {path}")
    observed = pd.Timestamp(payload.get("observed_at"))
    observed_date = observed.tz_convert(SHANGHAI).date() if not pd.isna(observed) and observed.tzinfo else None
    trade_day = pd.Timestamp(trade_date).date()
    evidence_class = payload.get("evidence_class", "same_day_forward")
    same_day_observation = payload.get("same_day_observation", evidence_class != "historical_catchup")
    valid_observation = (
        evidence_class == "same_day_forward"
        and same_day_observation is True
        and observed_date == trade_day
    ) or (
        evidence_class == "historical_catchup"
        and same_day_observation is False
        and observed_date is not None
        and observed_date > trade_day
    )
    if not valid_observation:
        raise RuntimeError(f"historical PIT receipt has the wrong observation date: {path}")
    # Revalidate that the current local artifacts can still reproduce T. The
    # dated receipt proves they were also observed after close on T.
    validate_existing_pit_sources(data_root, trade_date)
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description="Record after-close observation receipts for validated local PIT sources")
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--trade-date", required=True)
    parser.add_argument(
        "--allow-existing", action="store_true",
        help="for a historical catch-up, require a preserved same-day receipt instead of backdating one",
    )
    parser.add_argument(
        "--record-late-catchup", action="store_true",
        help="explicitly record current observation time as historical_catchup; never backdates evidence",
    )
    args = parser.parse_args()
    data_root = args.data_root.expanduser().resolve()
    now = datetime.now(SHANGHAI)
    if args.allow_existing and args.record_late_catchup:
        parser.error("--allow-existing and --record-late-catchup are mutually exclusive")
    if args.record_late_catchup:
        evidence = record_receipts(
            data_root, args.trade_date, now=now, allow_historical_catchup=True,
        )
    elif args.allow_existing and now.date() != pd.Timestamp(args.trade_date).date():
        evidence = verify_recorded_receipt(data_root, args.trade_date)
    else:
        evidence = record_receipts(data_root, args.trade_date, now=now)
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
