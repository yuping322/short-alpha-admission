#!/usr/bin/env python3
from __future__ import annotations

"""Return 0 for an open exchange day, 3 for a known closure, 2 if unknown."""

import argparse
import os
from pathlib import Path

import pandas as pd


OPEN = 0
UNKNOWN = 2
CLOSED = 3


def local_market_status(calendar_path: Path, trade_date: str) -> int:
    if not calendar_path.exists():
        return UNKNOWN
    frame = pd.read_parquet(calendar_path)
    if not {"trade_date", "is_open"}.issubset(frame.columns):
        return UNKNOWN
    date = pd.Timestamp(trade_date).normalize()
    dates = pd.to_datetime(frame["trade_date"], errors="coerce").dt.normalize()
    rows = frame.loc[dates.eq(date)]
    if rows.empty:
        return UNKNOWN
    return OPEN if pd.to_numeric(rows["is_open"], errors="coerce").eq(1).any() else CLOSED


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calendar", required=True, type=Path)
    parser.add_argument("--trade-date", required=True)
    args = parser.parse_args()
    status = local_market_status(args.calendar, args.trade_date)
    if status != UNKNOWN:
        return status
    token = os.environ.get("TUSHARE_TOKEN", "").strip()
    if not token:
        return UNKNOWN
    try:
        import tushare as ts

        date = pd.Timestamp(args.trade_date).strftime("%Y%m%d")
        frame = ts.pro_api(token, timeout=60).trade_cal(exchange="SSE", start_date=date, end_date=date)
        if frame is None or frame.empty or "is_open" not in frame:
            return UNKNOWN
        return OPEN if pd.to_numeric(frame["is_open"], errors="coerce").eq(1).any() else CLOSED
    except Exception:
        return UNKNOWN


if __name__ == "__main__":
    raise SystemExit(main())
