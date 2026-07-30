#!/usr/bin/env python3
"""Rebuild the local stock-daily cache from date-scoped Tushare queries.

The recovery is deliberately resumable.  Every exchange session is first
written to an isolated staging directory, then the complete window is
published atomically as both an aggregate parquet and the legacy per-symbol
files consumed by qsearch.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from short_alpha_admission.refresh.normalize import normalize  # noqa: E402


DAILY_FIELDS = (
    "ts_code,trade_date,open,high,low,close,pre_close,change,"
    "pct_chg,vol,amount"
)
OUTPUT_COLUMNS = [
    "trade_date",
    "stock_code",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "pct_change",
    "vwap",
]


def _atomic_parquet(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    frame.to_parquet(temporary, index=False)
    os.replace(temporary, path)


def _valid_session_file(path: Path, trade_date: pd.Timestamp) -> bool:
    if not path.exists():
        return False
    try:
        frame = pd.read_parquet(path, columns=["stock_code", "trade_date"])
    except (OSError, ValueError):
        return False
    dates = pd.to_datetime(frame.get("trade_date"), errors="coerce")
    return len(frame) >= 100 and dates.notna().all() and dates.eq(trade_date).all()


def _open_sessions(calendar_path: Path, start: str, end: str) -> list[pd.Timestamp]:
    frame = pd.read_parquet(calendar_path)
    frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
    frame["is_open"] = pd.to_numeric(frame["is_open"], errors="coerce")
    dates = frame.loc[
        frame["trade_date"].between(pd.Timestamp(start), pd.Timestamp(end))
        & frame["is_open"].eq(1),
        "trade_date",
    ]
    return sorted(pd.Timestamp(value).normalize() for value in dates.dropna().unique())


def _download_sessions(
    *,
    sessions: list[pd.Timestamp],
    staging_root: Path,
    sleep_seconds: float,
    retries: int,
) -> None:
    token = os.environ.get("TUSHARE_TOKEN", "").strip()
    if not token:
        raise RuntimeError("TUSHARE_TOKEN is required")
    import tushare as ts

    ts.set_token(token)
    pro = ts.pro_api(timeout=60)
    total = len(sessions)
    for index, trade_date in enumerate(sessions, start=1):
        path = staging_root / f"trade_date={trade_date.date()}.parquet"
        if _valid_session_file(path, trade_date):
            if index == total or index % 25 == 0:
                print(f"[download] {index}/{total} cached through {trade_date.date()}", flush=True)
            continue
        last_error: Exception | None = None
        for attempt in range(1, retries + 1):
            try:
                raw = pro.daily(trade_date=trade_date.strftime("%Y%m%d"), fields=DAILY_FIELDS)
                frame = normalize("stock_daily", raw)
                frame = frame.loc[frame["trade_date"].eq(trade_date), OUTPUT_COLUMNS]
                frame = frame.drop_duplicates(["stock_code", "trade_date"], keep="last")
                if len(frame) < 100:
                    raise RuntimeError(f"implausibly small session: {len(frame)} rows")
                _atomic_parquet(frame.sort_values("stock_code"), path)
                last_error = None
                break
            except Exception as error:  # network/vendor errors are retriable
                last_error = error
                if attempt < retries:
                    time.sleep(min(30.0, 2.0**attempt))
        if last_error is not None:
            raise RuntimeError(f"failed to download {trade_date.date()}: {last_error}") from last_error
        if index == total or index % 10 == 0:
            print(f"[download] {index}/{total} fetched through {trade_date.date()}", flush=True)
        if sleep_seconds:
            time.sleep(sleep_seconds)


def _load_complete_window(sessions: list[pd.Timestamp], staging_root: Path) -> pd.DataFrame:
    pieces: list[pd.DataFrame] = []
    for trade_date in sessions:
        path = staging_root / f"trade_date={trade_date.date()}.parquet"
        if not _valid_session_file(path, trade_date):
            raise RuntimeError(f"missing or invalid staged session: {trade_date.date()}")
        pieces.append(pd.read_parquet(path))
    frame = pd.concat(pieces, ignore_index=True)
    frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
    frame = frame.drop_duplicates(["stock_code", "trade_date"], keep="last")
    return frame.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)


def _publish(frame: pd.DataFrame, stock_root: Path) -> None:
    stock_root.mkdir(parents=True, exist_ok=True)
    total = frame["stock_code"].nunique()
    for index, (stock_code, piece) in enumerate(frame.groupby("stock_code", sort=True), start=1):
        path = stock_root / f"{stock_code.replace('.', '_')}.parquet"
        if path.exists():
            existing = pd.read_parquet(path)
            existing["trade_date"] = pd.to_datetime(existing["trade_date"], errors="coerce")
            piece = pd.concat([existing, piece], ignore_index=True)
            piece = piece.drop_duplicates("trade_date", keep="last").sort_values("trade_date")
        _atomic_parquet(piece[OUTPUT_COLUMNS], path)
        if index == total or index % 500 == 0:
            print(f"[publish] {index}/{total} symbols", flush=True)
    aggregate_path = stock_root / "stock_daily_full.parquet"
    aggregate = frame[OUTPUT_COLUMNS]
    if aggregate_path.exists():
        existing = pd.read_parquet(aggregate_path)
        existing["trade_date"] = pd.to_datetime(existing["trade_date"], errors="coerce")
        aggregate = pd.concat([existing, aggregate], ignore_index=True)
        aggregate = aggregate.drop_duplicates(["stock_code", "trade_date"], keep="last")
    aggregate = aggregate.sort_values(["stock_code", "trade_date"])
    _atomic_parquet(aggregate, aggregate_path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--sleep-seconds", type=float, default=0.15)
    parser.add_argument("--retries", type=int, default=4)
    args = parser.parse_args()

    data_root = args.data_root.expanduser().resolve()
    sessions = _open_sessions(data_root / "tushare" / "trade_cal" / "all.parquet", args.start, args.end)
    if not sessions:
        raise RuntimeError(f"no open sessions in {args.start}..{args.end}")
    staging_root = data_root / ".staging" / "stock_daily_recovery" / f"{args.start}_{args.end}"
    print(f"[recovery] {len(sessions)} sessions, staging={staging_root}", flush=True)
    _download_sessions(
        sessions=sessions,
        staging_root=staging_root,
        sleep_seconds=args.sleep_seconds,
        retries=args.retries,
    )
    frame = _load_complete_window(sessions, staging_root)
    observed = set(frame["trade_date"].dropna().unique())
    if len(observed) != len(sessions):
        raise RuntimeError(f"session coverage mismatch: expected={len(sessions)} observed={len(observed)}")
    _publish(frame, data_root / "stocks")
    print(
        f"[recovery] complete: rows={len(frame):,} symbols={frame['stock_code'].nunique():,} "
        f"dates={frame['trade_date'].min().date()}..{frame['trade_date'].max().date()}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
