#!/usr/bin/env python3
from __future__ import annotations

"""Ensure PIT name-change history exists for paper orders due to settle."""

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

import pandas as pd


REQUIRED_COLUMNS = {
    "stock_code", "name", "start_date", "end_date", "ann_date", "change_reason",
}


_A_SHARE_PREFIXES = (
    "000", "001", "002", "003", "300", "301",
    "600", "601", "603", "605", "688", "689",
    "43", "83", "87", "88", "92",
)


def _is_a_share(stock_code: str) -> bool:
    """Return whether a canonical code can enter equity settlement.

    Keep this check local instead of importing the core helper: a newer
    controller is allowed to guard an older frozen computation environment.
    """
    try:
        _, code = stock_code.split(".", 1)
    except ValueError:
        return False
    return len(code) == 6 and code.isdigit() and code.startswith(_A_SHARE_PREFIXES)


def pending_codes(books_root: Path, book_prefix: str, trade_date: str) -> list[str]:
    target = pd.Timestamp(trade_date).normalize()
    codes: set[str] = set()
    for state_path in sorted(books_root.glob(f"{book_prefix}*/state.json")):
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for order in state.get("pending_t_plus_1", []):
            planned = pd.to_datetime(order.get("planned_entry_date"), errors="coerce")
            code = str(order.get("stock_code") or "")
            if (
                code
                and _is_a_share(code)
                and not pd.isna(planned)
                and planned.normalize() <= target
            ):
                codes.add(code)
    return sorted(codes)


def _output_path(data_root: Path, stock_code: str) -> Path:
    return data_root / "tushare" / "namechange" / f"{stock_code.replace('.', '_')}.parquet"


def _history_covers(path: Path, stock_code: str, trade_date: str) -> bool:
    if not path.is_file():
        return False
    try:
        frame = pd.read_parquet(path)
    except (OSError, ValueError):
        return False
    if frame.empty or not REQUIRED_COLUMNS.issubset(frame.columns):
        return False
    target = pd.Timestamp(trade_date).normalize()
    starts = pd.to_datetime(frame["start_date"], errors="coerce").dt.normalize()
    ends = pd.to_datetime(frame["end_date"], errors="coerce").dt.normalize()
    codes = frame["stock_code"].astype(str)
    return bool((codes.eq(stock_code) & starts.le(target) & (ends.isna() | ends.ge(target))).any())


def _ts_code(stock_code: str) -> str:
    exchange, code = stock_code.split(".", 1)
    return f"{code}.{exchange.upper()}"


def _fetch_history(pro: Any, stock_code: str, *, attempts: int = 3) -> pd.DataFrame:
    error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            frame = pro.namechange(
                ts_code=_ts_code(stock_code),
                fields="ts_code,name,start_date,end_date,ann_date,change_reason",
            )
            if frame is None or frame.empty:
                raise RuntimeError(f"Tushare returned no namechange history for {stock_code}")
            frame = frame.copy()
            frame["stock_code"] = stock_code
            missing = REQUIRED_COLUMNS - set(frame.columns)
            if missing:
                raise RuntimeError(f"namechange response missing columns for {stock_code}: {sorted(missing)}")
            return frame[sorted(REQUIRED_COLUMNS)]
        except Exception as exc:  # retry transient API and transport failures
            error = exc
            if attempt < attempts:
                time.sleep(float(attempt))
    assert error is not None
    raise error


def ensure_pending_namechange(
    *,
    books_root: Path,
    book_prefix: str,
    data_root: Path,
    trade_date: str,
    pro: Any,
) -> dict[str, Any]:
    codes = pending_codes(books_root, book_prefix, trade_date)
    missing = [code for code in codes if not _history_covers(_output_path(data_root, code), code, trade_date)]
    written: list[str] = []
    for code in missing:
        frame = _fetch_history(pro, code)
        path = _output_path(data_root, code)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{os.getpid()}.writing")
        frame.to_parquet(temporary, index=False)
        os.replace(temporary, path)
        if not _history_covers(path, code, trade_date):
            raise RuntimeError(f"published namechange history does not cover {trade_date}: {code}")
        written.append(code)
    return {
        "trade_date": trade_date,
        "pending_code_count": len(codes),
        "refreshed_code_count": len(written),
        "refreshed_codes": written,
        "status": "PASS",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--books-root", required=True, type=Path)
    parser.add_argument("--book-prefix", required=True)
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--trade-date", required=True)
    args = parser.parse_args()

    codes = pending_codes(args.books_root, args.book_prefix, args.trade_date)
    missing = [
        code for code in codes
        if not _history_covers(_output_path(args.data_root, code), code, args.trade_date)
    ]
    if missing:
        import tushare

        pro = tushare.pro_api(timeout=60)
    else:
        pro = None
    result = ensure_pending_namechange(
        books_root=args.books_root,
        book_prefix=args.book_prefix,
        data_root=args.data_root,
        trade_date=args.trade_date,
        pro=pro,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
