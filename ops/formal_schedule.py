#!/usr/bin/env python3
from __future__ import annotations

"""Run missing formal trading sessions in order before the requested date."""

import argparse
import json
import subprocess
from pathlib import Path

import pandas as pd


def scheduled_trade_dates(book: Path, calendar_path: Path, target_date: str) -> list[str]:
    target = pd.Timestamp(target_date).normalize()
    state_path = book / "state.json"
    first_eligible = None
    config_path = book / "book_config.json"
    if config_path.exists():
        first_eligible = json.loads(config_path.read_text(encoding="utf-8")).get("first_eligible_trade_date")
    last_date = None
    if state_path.exists():
        last_date = json.loads(state_path.read_text(encoding="utf-8")).get("last_trade_date")

    calendar = pd.DataFrame()
    if calendar_path.exists():
        calendar = pd.read_parquet(calendar_path)
    known_target_closed = False
    open_dates: list[pd.Timestamp] = []
    if not calendar.empty and {"trade_date", "is_open"}.issubset(calendar.columns):
        dates = pd.to_datetime(calendar["trade_date"], errors="coerce").dt.normalize()
        is_open = pd.to_numeric(calendar["is_open"], errors="coerce").eq(1)
        known_target_closed = bool(dates.eq(target).any() and not is_open.loc[dates.eq(target)].any())
        open_dates = sorted(dates.loc[is_open & dates.le(target)].dropna().drop_duplicates().tolist())

    lower = pd.Timestamp(last_date).normalize() if last_date else None
    if first_eligible:
        eligible = pd.Timestamp(first_eligible).normalize()
        lower = max(lower, eligible - pd.Timedelta(days=1)) if lower is not None else eligible - pd.Timedelta(days=1)
    pending = [date for date in open_dates if (lower is None or date > lower)]
    if target.dayofweek < 5 and not known_target_closed and target not in pending and (lower is None or target > lower):
        # The local calendar may lag on T. The bounded refresh inside the
        # pipeline remains the authoritative fail-closed test for that date.
        pending.append(target)
    return [date.strftime("%Y-%m-%d") for date in sorted(set(pending))]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--book", required=True, type=Path)
    parser.add_argument("--calendar", required=True, type=Path)
    parser.add_argument("--pipeline", required=True, type=Path)
    parser.add_argument("--trade-date", required=True)
    args = parser.parse_args()
    dates = scheduled_trade_dates(args.book, args.calendar, args.trade_date)
    if not dates:
        print(f"formal scheduler: no open session due through {args.trade_date}", flush=True)
        return 0
    for trade_date in dates:
        print(f"formal scheduler: run {trade_date}", flush=True)
        result = subprocess.run([str(args.pipeline), trade_date], check=False)
        if result.returncode:
            print(f"formal scheduler: {trade_date} failed with exit={result.returncode}", flush=True)
            return result.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
