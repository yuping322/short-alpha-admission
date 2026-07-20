#!/usr/bin/env python3
"""
PIT 发布时刻审计 — 龙虎榜数据可用性验证

记录每次对 lhb_detail_summary 的读取时机，与收盘时刻比较。
累积 CSV 日志可证明数据是否在收盘后稳定可用。

用法:
  python3 tools/pit_lhb_audit.py
  # 读取当前数据，记录文件 mtime 和 fetched_at，追加到 PIT 审计日志

输出:
  output/trial_census/pit_audit_lhb.csv  — 时序审计日志
  stdout 打印本日验证结果

集成到 daily_paper_pipeline.sh:
  # 在 Step 1 (data update) 之后, Step 2 之前:
  cd "$PROJECT"
  "$VENV_P/bin/python3" -u tools/pit_lhb_audit.py >> "$LOG_FILE" 2>&1
"""

from __future__ import annotations

import csv
import os
import sys
import time as time_module
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

# ── Path setup ──────────────────────────────────────────────
PROJECT_ROOT = Path(__file__).resolve().parents[1]
ROOT = PROJECT_ROOT
SRC = PROJECT_ROOT / "src"
sys.path.insert(0, str(SRC))

from short_alpha_admission.market_data.local_tushare import LocalTushareProvider
from short_alpha_admission.market_data.contracts import DataRequest
from short_alpha_admission.data_catalog import (
    verify_publish_time_assumption,
    SourceSnapshot,
)

OUTPUT_DIR = PROJECT_ROOT / "var" / "trial_census"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

AUDIT_LOG = OUTPUT_DIR / "pit_audit_lhb.csv"
MARKET_CLOSE_HOUR = 15  # CST
MARKET_CLOSE_TZ = "Asia/Shanghai"
REQUIRED_PROOF_POINTS = 20  # 积累 20+ 个数据点后可认定


def _get_market_close_today() -> datetime:
    """Return today's market close datetime in CST."""
    import pytz

    tz = pytz.timezone(MARKET_CLOSE_TZ)
    now_local = datetime.now(tz)
    close_dt = tz.localize(
        datetime(now_local.year, now_local.month, now_local.day, MARKET_CLOSE_HOUR, 0, 0)
    )
    return close_dt


def _load_existing_log() -> list[dict]:
    """Load existing PIT audit log entries."""
    if not AUDIT_LOG.exists():
        return []
    try:
        df = pd.read_csv(AUDIT_LOG)
        return df.to_dict("records")
    except (pd.errors.EmptyDataError, Exception):
        return []


def _append_log_entry(entry: dict) -> None:
    """Append a single audit entry to the CSV log."""
    file_exists = AUDIT_LOG.exists()
    with open(AUDIT_LOG, "a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=sorted(entry.keys()))
        if not file_exists:
            writer.writeheader()
        writer.writerow(entry)


def check_proof_sufficient(log_entries: list[dict]) -> dict[str, object]:
    """Check if accumulated PIT proof is sufficient to upgrade known_at."""
    if len(log_entries) < REQUIRED_PROOF_POINTS:
        return {
            "sufficient": False,
            "n_entries": len(log_entries),
            "required": REQUIRED_PROOF_POINTS,
            "status": f"收集了 {len(log_entries)}/{REQUIRED_PROOF_POINTS} 个数据点，尚未达到统计显著门槛",
        }

    verified = [e for e in log_entries if e.get("verified") == "True"]
    unverified = [e for e in log_entries if e.get("verified") == "False"]

    verified_ratio = len(verified) / len(log_entries)

    if verified_ratio >= 0.95:
        return {
            "sufficient": True,
            "n_entries": len(log_entries),
            "required": REQUIRED_PROOF_POINTS,
            "verified_ratio": verified_ratio,
            "status": (
                f"✅ PIT proof sufficient: {len(verified)}/{len(log_entries)} "
                f"entries verified ({verified_ratio:.1%}). "
                f"Can upgrade known_at from T_after_close_assumed to T_close_verified."
            ),
        }
    else:
        return {
            "sufficient": False,
            "n_entries": len(log_entries),
            "required": REQUIRED_PROOF_POINTS,
            "verified_ratio": verified_ratio,
            "status": (
                f"⚠️ PIT proof insufficient: only {len(verified)}/{len(log_entries)} "
                f"entries verified ({verified_ratio:.1%}). Need ≥95%."
            ),
        }


def main():
    provider = LocalTushareProvider(ROOT)

    # Step 1: Read LHB data to trigger file mtime and fetched_at recording
    print(f"\n[{datetime.now(timezone.utc).isoformat(timespec='seconds')}Z] "
          f"Reading lhb_detail_summary...", flush=True)
    data = provider.read(
        "lhb_detail_summary",
        DataRequest.build(start="2025-06-01", end=None),
    )
    n_records = len(data)
    date_range = ""
    if not data.empty and "trade_date" in data.columns:
        date_range = f"{data['trade_date'].min()} ~ {data['trade_date'].max()}"
    print(f"  Read {n_records} records ({date_range})", flush=True)

    # Step 2: Get recorded timestamps
    fet_ts = provider.fetched_at("lhb_detail_summary")
    mtimes = provider.source_file_mtimes("lhb_detail_summary")

    fet_ts_str = (
        pd.Timestamp(fet_ts, unit="s", tz="UTC").tz_convert(MARKET_CLOSE_TZ).isoformat(timespec="seconds")
        if fet_ts else None
    )

    print(f"  fetched_at: {fet_ts_str}", flush=True)
    print(f"  source files: {len(mtimes)}", flush=True)

    # Step 3: Build a SourceSnapshot for publish time verification
    actual_fetch_ts_utc = (
        pd.Timestamp(fet_ts, unit="s", tz="UTC").isoformat(timespec="seconds")
        if fet_ts else None
    )

    known_at = (
        data.attrs.get("known_at_policy", "T_after_close_assumed")
        if hasattr(data, "attrs") else "T_after_close_assumed"
    )

    snapshot = SourceSnapshot(
        logical_name="lhb_detail_summary",
        paths=tuple(str(m["path"]) for m in mtimes),
        file_count=len(mtimes),
        byte_count=0,
        date_min=None,
        date_max=None,
        fingerprint="",
        status="PASS",
        issues=[],
        known_at_policy=known_at,
        unit_contract=None,
        actual_fetch_ts=actual_fetch_ts_utc,
    )

    # Step 4: Run verification
    result = verify_publish_time_assumption(snapshot, market_close_hour=MARKET_CLOSE_HOUR)
    print(f"\n  PIT Verification:", flush=True)
    print(f"    status: {result['status']}", flush=True)
    print(f"    verified: {result['verified']}", flush=True)
    print(f"    hours_after_close: {result.get('hours_after_close', 'N/A')}", flush=True)
    print(f"    detail: {result.get('detail', 'N/A')}", flush=True)

    # Step 5: Record to audit log
    entry = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "fetched_at_cst": fet_ts_str or "",
        "n_source_files": len(mtimes),
        "n_records": n_records,
        "verified": str(result.get("verified", False)),
        "status": result.get("status", "unknown"),
        "hours_after_close": str(round(result.get("hours_after_close", -1), 2)),
        "detail": result.get("detail", ""),
    }
    _append_log_entry(entry)

    # Step 6: Check accumulated proof
    existing = _load_existing_log()
    proof = check_proof_sufficient(existing)
    print(f"\n  Accumulated proof:", flush=True)
    print(f"    entries: {proof['n_entries']}/{proof['required']}", flush=True)
    print(f"    status: {proof['status']}", flush=True)

    # If sufficient, print actionable message
    if proof.get("sufficient"):
        print(f"\n  {'='*60}", flush=True)
        print(f"  ✅ PIT PROOF SUFFICIENT", flush=True)
        print(f"  {'='*60}", flush=True)
        print(f"  Action: Update strategy cards:", flush=True)
        print(f"    1. Remove 'publish_time_uncertain' from hard_blocks", flush=True)
        print(f"    2. Change known_at to 'T_close_verified'", flush=True)
        print(f"    3. Impact: all LHB overlay variants become admissible", flush=True)

    return 0


if __name__ == "__main__":
    sys.exit(main())
