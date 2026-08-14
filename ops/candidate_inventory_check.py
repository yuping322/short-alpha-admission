#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

PROJECT = Path(__file__).resolve().parents[1]

from short_alpha_admission.config import load_config


def _is_runnable(allocation: object) -> bool:
    return bool(getattr(
        allocation,
        "is_runnable",
        getattr(allocation, "enabled", False)
        and getattr(allocation, "run_state", "ACTIVE") in {"ACTIVE", "SHADOW"},
    ))


def check_candidate_inventory(
    output_root: Path,
    book_prefix: str,
    profile: Path,
    trade_date: str,
) -> dict[str, object]:
    expected_allocations = [item for item in load_config(profile, project_root=PROJECT).allocations if item.enabled]
    expected = {item.strategy_id for item in expected_allocations}
    runnable_ids = {item.strategy_id for item in expected_allocations if _is_runnable(item)}
    inventory_only_ids = expected - runnable_ids
    frames: list[pd.DataFrame] = []
    shard_status: dict[str, str] = {}
    inventory_errors: list[str] = []
    health_errors: list[str] = []
    combined_book = output_root / book_prefix
    if (combined_book / "sessions").is_dir():
        inventory_errors.append(f"combined_book_not_allowed:{combined_book}")
    for candidate_book in output_root.glob(f"{book_prefix}_*"):
        status_path = candidate_book / "sessions" / f"trade_date={trade_date}" / "strategy_status.csv"
        if not status_path.is_file():
            continue
        try:
            status_rows = pd.read_csv(status_path)
        except (OSError, ValueError):
            continue
        if len(status_rows) > 1:
            inventory_errors.append(
                f"combined_book_not_allowed:{candidate_book}:strategy_rows={len(status_rows)}"
            )
    for allocation in expected_allocations:
        strategy_id = allocation.strategy_id
        session = output_root / f"{book_prefix}_{strategy_id}" / "sessions" / f"trade_date={trade_date}"
        manifest_path = session / "manifest.json"
        status_path = session / "strategy_status.csv"
        if strategy_id in inventory_only_ids and (manifest_path.exists() or status_path.exists()):
            inventory_errors.append(f"{strategy_id}:inventory_only_session_exists")
            shard_status[strategy_id] = "UNEXPECTED_SESSION"
            continue
        if not manifest_path.exists() or not status_path.exists():
            if strategy_id in inventory_only_ids:
                shard_status[strategy_id] = "INVENTORY_ONLY"
                continue
            inventory_errors.append(f"{strategy_id}:missing_session_artifacts")
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            inventory_errors.append(f"{strategy_id}:invalid_manifest")
            continue
        shard_status[strategy_id] = str(manifest.get("status", "UNKNOWN"))
        if shard_status[strategy_id] != "COMPLETE":
            inventory_errors.append(f"{strategy_id}:session_{shard_status[strategy_id]}")
        try:
            frame = pd.read_csv(status_path)
        except Exception as exc:
            inventory_errors.append(f"{strategy_id}:invalid_strategy_status:{type(exc).__name__}")
            continue
        if len(frame) != 1:
            inventory_errors.append(f"{strategy_id}:strategy_status_row_count:{len(frame)}")
            continue
        if str(frame.iloc[0].get("strategy_id", "")) != strategy_id:
            inventory_errors.append(f"{strategy_id}:strategy_status_book_mismatch")
            continue
        frame["book_strategy_id"] = strategy_id
        frames.append(frame)

    combined = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    actual = set(combined.get("strategy_id", pd.Series(dtype=str)).astype(str))
    duplicates = sorted(
        combined.loc[combined.duplicated("strategy_id", keep=False), "strategy_id"].astype(str).unique()
    ) if not combined.empty else []
    # Inventory-only rows are tracked by the profile and index without a
    # synthetic NOT_RUN session.  Only runnable rows are required to emit
    # immutable daily artifacts.
    missing = sorted(runnable_ids - actual)
    unexpected = sorted(actual - expected)
    failures = combined[
        combined.get("status", pd.Series(dtype=str)).isin(["FAILED", "DATA_BLOCKED"])
    ] if not combined.empty else pd.DataFrame()
    if duplicates:
        inventory_errors.append(f"duplicate_strategy_ids:{','.join(duplicates)}")
    if missing:
        inventory_errors.append(f"missing_strategy_ids:{','.join(missing)}")
    if unexpected:
        inventory_errors.append(f"unexpected_strategy_ids:{','.join(unexpected)}")
    if not failures.empty:
        health_errors.append(
            "strategy_failures:" + ",".join(
                f"{row.strategy_id}:{row.status}" for row in failures.itertuples(index=False)
            )
        )
    not_run = combined[
        combined.get("status", pd.Series(dtype=str)).eq("NOT_RUN")
        & combined.get("strategy_id", pd.Series(dtype=str)).astype(str).isin(runnable_ids)
    ] if not combined.empty else pd.DataFrame()
    if not not_run.empty:
        health_errors.append("runnable_not_run:" + ",".join(not_run["strategy_id"].astype(str)))
    allowed = {"READY", "NO_SIGNAL", "OBSERVATION_ONLY", "FAILED", "DATA_BLOCKED", "NOT_RUN"}
    unknown = combined[~combined.get("status", pd.Series(dtype=str)).isin(allowed)] if not combined.empty else pd.DataFrame()
    if not unknown.empty:
        health_errors.append("unknown_strategy_status:" + ",".join(unknown["strategy_id"].astype(str)))
    return {
        "schema_version": "candidate_inventory_check/2.0",
        "trade_date": trade_date,
        "book_prefix": book_prefix,
        "expected_strategy_count": len(expected),
        "runnable_strategy_count": len(runnable_ids),
        "inventory_only_strategy_ids": sorted(inventory_only_ids),
        "observed_strategy_count": len(actual),
        "book_status": shard_status,
        "status_counts": combined.get("status", pd.Series(dtype=str)).value_counts().to_dict(),
        "inventory_errors": inventory_errors,
        "health_errors": health_errors,
        "inventory_status": "PASS" if not inventory_errors else "FAIL",
        "health_status": "PASS" if not health_errors else "FAIL",
        "status": "PASS" if not inventory_errors and not health_errors else "FAIL",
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
