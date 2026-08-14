#!/usr/bin/env python3
"""Download point-in-time CSI1000 constituent snapshots from Tushare."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import pandas as pd


def _normalise(frame: pd.DataFrame) -> pd.DataFrame:
    from short_alpha_admission.data import normalize_stock_code

    con_column = "con_code" if "con_code" in frame.columns else "constituent_code"
    result = frame.rename(columns={con_column: "stock_code", "trade_date": "snapshot_date"}).copy()
    result["stock_code"] = result["stock_code"].map(normalize_stock_code)
    result["snapshot_date"] = pd.to_datetime(result["snapshot_date"], errors="coerce")
    result["weight"] = pd.to_numeric(result["weight"], errors="coerce")
    result = result.dropna(subset=["stock_code", "snapshot_date"])
    result = result.drop_duplicates(["snapshot_date", "stock_code"], keep="last")
    return result[["snapshot_date", "stock_code", "weight"]].sort_values(
        ["snapshot_date", "stock_code"]
    ).reset_index(drop=True)


def download(pro, start: str, end: str) -> pd.DataFrame:
    start_year = pd.Timestamp(start).year
    end_year = pd.Timestamp(end).year
    pieces = []
    for year in range(start_year, end_year + 1):
        year_start = max(pd.Timestamp(start), pd.Timestamp(f"{year}-01-01"))
        year_end = min(pd.Timestamp(end), pd.Timestamp(f"{year}-12-31"))
        frame = pro.index_weight(
            index_code="000852.SH",
            start_date=year_start.strftime("%Y%m%d"),
            end_date=year_end.strftime("%Y%m%d"),
            fields="index_code,con_code,trade_date,weight",
        )
        if frame is not None and not frame.empty:
            pieces.append(frame)
        print(f"{year}: {0 if frame is None else len(frame):,} rows", flush=True)
    if not pieces:
        raise RuntimeError("Tushare returned no CSI1000 index_weight rows")
    result = _normalise(pd.concat(pieces, ignore_index=True))
    counts = result.groupby("snapshot_date")["stock_code"].nunique()
    incomplete = counts[counts.lt(950)]
    if not incomplete.empty:
        raise RuntimeError(f"incomplete CSI1000 snapshots: {incomplete.to_dict()}")
    return result


def main() -> int:
    project = Path(os.environ.get("SAA_PROJECT_ROOT", Path(__file__).resolve().parents[2])).resolve()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default="2020-01-01")
    parser.add_argument("--end", default=pd.Timestamp.today().strftime("%Y-%m-%d"))
    parser.add_argument(
        "--output",
        type=Path,
        default=project / "data" / "tushare" / "index_weight" / "csi1000_pit.parquet",
    )
    args = parser.parse_args()

    import tushare

    frame = download(tushare.pro_api(timeout=60), args.start, args.end)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_name(f".{args.output.name}.tmp")
    frame.to_parquet(temporary, index=False)
    os.replace(temporary, args.output)
    print(
        f"Done: {len(frame):,} rows, {frame.snapshot_date.nunique()} snapshots, "
        f"{frame.snapshot_date.min().date()} -> {frame.snapshot_date.max().date()}\n"
        f"Output: {args.output}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
