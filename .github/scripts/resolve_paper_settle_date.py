#!/usr/bin/env python3
"""Resolve an after-close-safe paper settle date for GitHub Actions.

Used by daily_paper*.yml after market-data restore so SSE holidays are honored
even when the checked-out runtime tag lacks the newer CI helpers.
"""

from __future__ import annotations

import argparse
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

SHANGHAI = ZoneInfo("Asia/Shanghai")


class CalendarCoverageError(RuntimeError):
    """Trade calendar parquet is missing or lacks a row for the requested session."""


def _last_open_on_or_before(calendar_path: Path, trade_date: str) -> str | None:
    if not calendar_path.is_file():
        raise CalendarCoverageError(
            f"trade_cal file missing at {calendar_path}; refresh calendar before settling paper"
        )
    calendar = pd.read_parquet(calendar_path, columns=["trade_date", "is_open"])
    days = pd.to_datetime(calendar["trade_date"], errors="coerce").dt.strftime("%Y-%m-%d")
    flags = pd.to_numeric(calendar["is_open"], errors="coerce")
    requested_flags = flags[days.eq(trade_date)]
    if requested_flags.empty:
        raise CalendarCoverageError(
            f"trade_cal has no row for {trade_date}; refresh calendar before settling paper"
        )
    if not requested_flags.eq(0).all():
        return None
    dates = days[flags.eq(1)]
    eligible = dates[dates.le(trade_date)]
    if eligible.empty:
        return None
    return str(eligible.max())


def resolve(requested: str, *, calendar_path: Path, now: datetime | None = None, explicit: bool = False) -> tuple[str, str]:
    current = now or datetime.now(SHANGHAI)
    if current.tzinfo is None:
        current = current.replace(tzinfo=SHANGHAI)
    else:
        current = current.astimezone(SHANGHAI)
    today = current.date().isoformat()
    if explicit:
        # Keep caller-selected session (holiday skip is handled inside run_daily_paper_ci).
        return requested, "explicit"
    if requested != today or current.hour >= 20:
        if requested == today and current.hour >= 20:
            safe = _last_open_on_or_before(calendar_path, today) or today
            note = "after_close"
            if safe != today:
                note = f"after_close_holiday_clamp:{today}->{safe}"
            return safe, note
        safe = _last_open_on_or_before(calendar_path, requested) or requested
        return safe, "as_requested" if safe == requested else f"open_clamp:{requested}->{safe}"
    provisional = (pd.Timestamp(current.date()) - pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    safe = _last_open_on_or_before(calendar_path, provisional) or provisional
    return safe, f"before_close_clamp:{requested}->{safe}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--requested", required=True)
    parser.add_argument("--calendar", default="data/tushare/trade_cal/all.parquet")
    parser.add_argument("--explicit", action="store_true")
    parser.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT", ""))
    args = parser.parse_args()
    date, note = resolve(args.requested, calendar_path=Path(args.calendar), explicit=args.explicit)
    print(f"settle_date={date}")
    print(f"settle_note={note}")
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as fh:
            fh.write(f"date={date}\n")
            fh.write(f"note={note}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
