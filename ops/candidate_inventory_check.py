#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))

from short_alpha_admission.config import load_config


def check_candidate_inventory(
    output_root: Path,
    book_prefix: str,
    profile: Path,
    trade_date: str,
) -> dict[str, object]:
    expected_allocations = [item for item in load_config(profile).allocations if item.enabled]
    expected = {item.strategy_id for item in expected_allocations}
    frames: list[pd.DataFrame] = []
    shard_status: dict[str, str] = {}
    errors: list[str] = []
    for allocation in expected_allocations:
        strategy_id = allocation.strategy_id
        session = output_root / f"{book_prefix}_{strategy_id}" / "sessions" / f"trade_date={trade_date}"
        manifest_path = session / "manifest.json"
        status_path = session / "strategy_status.csv"
        if not manifest_path.exists() or not status_path.exists():
            errors.append(f"{strategy_id}:missing_session_artifacts")
            continue
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        shard_status[strategy_id] = str(manifest.get("status", "UNKNOWN"))
        if shard_status[strategy_id] != "COMPLETE":
            errors.append(f"{strategy_id}:session_{shard_status[strategy_id]}")
        frame = pd.read_csv(status_path)
        frame["book_strategy_id"] = strategy_id
        frames.append(frame)

    combined = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    actual = set(combined.get("strategy_id", pd.Series(dtype=str)).astype(str))
    duplicates = sorted(
        combined.loc[combined.duplicated("strategy_id", keep=False), "strategy_id"].astype(str).unique()
    ) if not combined.empty else []
    missing = sorted(expected - actual)
    unexpected = sorted(actual - expected)
    failures = combined[
        combined.get("status", pd.Series(dtype=str)).isin(["FAILED", "DATA_BLOCKED"])
    ] if not combined.empty else pd.DataFrame()
    if duplicates:
        errors.append(f"duplicate_strategy_ids:{','.join(duplicates)}")
    if missing:
        errors.append(f"missing_strategy_ids:{','.join(missing)}")
    if unexpected:
        errors.append(f"unexpected_strategy_ids:{','.join(unexpected)}")
    if not failures.empty:
        errors.append(
            "strategy_failures:" + ",".join(
                f"{row.strategy_id}:{row.status}" for row in failures.itertuples(index=False)
            )
        )
    return {
        "schema_version": "candidate_inventory_check/1.0",
        "trade_date": trade_date,
        "book_prefix": book_prefix,
        "expected_strategy_count": len(expected),
        "observed_strategy_count": len(actual),
        "book_status": shard_status,
        "status_counts": combined.get("status", pd.Series(dtype=str)).value_counts().to_dict(),
        "errors": errors,
        "status": "PASS" if not errors else "FAIL",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify that isolated candidate books cover the full inventory")
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--book-prefix", required=True)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--trade-date", required=True)
    args = parser.parse_args()
    result = check_candidate_inventory(
        args.output_root.expanduser().resolve(), args.book_prefix,
        args.profile.expanduser().resolve(), args.trade_date,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
