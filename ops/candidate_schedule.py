#!/usr/bin/env python3
from __future__ import annotations

"""Catch up incomplete candidate books in date order before today's run."""

import argparse
import json
import subprocess
from pathlib import Path

import pandas as pd


def scheduled_candidate_dates(
    output_root: Path,
    book_prefix: str,
    calendar_path: Path,
    target_date: str,
) -> list[str]:
    books = sorted(output_root.glob(f"{book_prefix}_*"))
    lower_bounds: list[pd.Timestamp] = []
    for book in books:
        config_path = book / "book_config.json"
        if not config_path.exists():
            continue
        config = json.loads(config_path.read_text(encoding="utf-8"))
        state_path = book / "state.json"
        if state_path.exists():
            last = json.loads(state_path.read_text(encoding="utf-8")).get("last_trade_date")
            if last:
                lower_bounds.append(pd.Timestamp(last).normalize())
                continue
        first = config.get("first_eligible_trade_date")
        if first:
            lower_bounds.append(pd.Timestamp(first).normalize() - pd.Timedelta(days=1))

    target = pd.Timestamp(target_date).normalize()
    lower = min(lower_bounds) if lower_bounds else target - pd.Timedelta(days=1)
    calendar = pd.read_parquet(calendar_path) if calendar_path.exists() else pd.DataFrame()
    known_target_closed = False
    pending: list[pd.Timestamp] = []
    if not calendar.empty and {"trade_date", "is_open"}.issubset(calendar.columns):
        dates = pd.to_datetime(calendar["trade_date"], errors="coerce").dt.normalize()
        is_open = pd.to_numeric(calendar["is_open"], errors="coerce").eq(1)
        known_target_closed = bool(dates.eq(target).any() and not is_open.loc[dates.eq(target)].any())
        pending = sorted(
            dates.loc[is_open & dates.gt(lower) & dates.le(target)].dropna().drop_duplicates().tolist()
        )
    if target.dayofweek < 5 and not known_target_closed and target not in pending and target > lower:
        pending.append(target)
    return [date.strftime("%Y-%m-%d") for date in sorted(set(pending))]


def candidate_completion_error(output_root: Path, book_prefix: str, trade_date: str) -> str | None:
    """Return why a nominally successful runner did not finish its aggregate stage."""
    manifest_path = output_root.parent / f"candidate-manifest-{trade_date}.json"
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        return f"completion manifest missing or invalid: {manifest_path} ({type(error).__name__})"
    if payload.get("trade_date") != trade_date:
        return f"completion manifest trade_date mismatch: {manifest_path}"
    if payload.get("book_prefix") != book_prefix:
        return f"completion manifest book_prefix mismatch: {manifest_path}"
    try:
        failure_count = int(payload.get("failure_count", -1))
    except (TypeError, ValueError):
        failure_count = -1
    if failure_count != 0:
        return f"completion manifest reports failure_count={failure_count}: {manifest_path}"
    return None


def candidate_sessions_exist(output_root: Path, book_prefix: str, trade_date: str) -> bool:
    pattern = f"{book_prefix}_*/sessions/trade_date={trade_date}/manifest.json"
    return any(output_root.glob(pattern))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--book-prefix", required=True)
    parser.add_argument("--calendar", required=True, type=Path)
    parser.add_argument("--runner", required=True, type=Path)
    parser.add_argument("--trade-date", required=True)
    args = parser.parse_args()
    dates = scheduled_candidate_dates(
        args.output_root, args.book_prefix, args.calendar, args.trade_date,
    )
    if not dates:
        completion_error = candidate_completion_error(
            args.output_root, args.book_prefix, args.trade_date,
        )
        if completion_error and candidate_sessions_exist(
            args.output_root, args.book_prefix, args.trade_date,
        ):
            # Every shard may have advanced its state while the aggregate
            # inventory/index/portfolio stage crashed. Force an idempotent
            # target-date rerun so a missing completion manifest cannot be
            # mistaken for "nothing due" on the next scheduler invocation.
            print(
                f"candidate scheduler: recover incomplete aggregate for {args.trade_date}: "
                f"{completion_error}",
                flush=True,
            )
            dates = [args.trade_date]
        else:
            print(f"candidate scheduler: no open session due through {args.trade_date}", flush=True)
            return 0
    for trade_date in dates:
        print(f"candidate scheduler: run {trade_date}", flush=True)
        result = subprocess.run(["/bin/bash", str(args.runner), trade_date], check=False)
        if result.returncode:
            print(f"candidate scheduler: {trade_date} failed with exit={result.returncode}", flush=True)
            return result.returncode
        completion_error = candidate_completion_error(args.output_root, args.book_prefix, trade_date)
        if completion_error:
            print(f"candidate scheduler: {trade_date} failed: {completion_error}", flush=True)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
