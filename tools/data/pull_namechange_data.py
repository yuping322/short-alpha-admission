#!/usr/bin/env python3
"""Download tushare namechange data for all A-share stocks.

Produces per-stock parquet files under ``data/tushare/namechange/`` for use
by the PIT ST flag reconstruction module (``pit_st.py``).

Usage
-----
    .venv/bin/python tools/data/pull_namechange_data.py

Requires a valid tushare API token set via environment variable
``TUSHARE_TOKEN`` or the default tushare token configuration.
"""

from __future__ import annotations

import argparse
import os
import time
from pathlib import Path

import pandas as pd

PROJECT = Path(os.environ.get("SAA_PROJECT_ROOT", Path(__file__).resolve().parents[2])).resolve()
from short_alpha_admission.data import normalize_stock_code


def _load_stock_basic(data_root: Path) -> pd.DataFrame:
    path = data_root / "tushare" / "stock_basic" / "static.parquet"
    if not path.exists():
        raise FileNotFoundError(f"stock_basic not found: {path}")
    df = pd.read_parquet(path, columns=["stock_code"])
    df["stock_code"] = df["stock_code"].map(normalize_stock_code)
    return df.dropna(subset=["stock_code"])


def _valid_history_file(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        frame = pd.read_parquet(
            path, columns=["stock_code", "name", "start_date", "end_date", "ann_date"],
        )
    except Exception:
        return False
    if frame.empty or frame["name"].isna().any():
        return False
    start = pd.to_datetime(frame["start_date"], errors="coerce")
    end = pd.to_datetime(frame["end_date"], errors="coerce")
    announced = pd.to_datetime(frame["ann_date"], errors="coerce").fillna(start)
    return bool(
        start.notna().all()
        and announced.le(start).all()
        and (end.isna() | end.ge(start)).all()
        and not frame.assign(_start=start).duplicated(["stock_code", "_start", "name"]).any()
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-root",
        type=Path,
        default=PROJECT / "data",
        help="canonical data root (default: project data/)",
    )
    parser.add_argument(
        "--stock-code",
        action="append",
        dest="stock_codes",
        help="only repair this normalized code; repeat for multiple codes, e.g. sz.001356",
    )
    parser.add_argument(
        "--requests-per-minute",
        type=int,
        default=450,
        help="pace API calls below the vendor limit; 0 disables pacing (default: 450)",
    )
    args = parser.parse_args(argv)
    if args.requests_per_minute < 0:
        parser.error("--requests-per-minute must be >= 0")

    data_root = args.data_root.expanduser().resolve()
    output_dir = data_root / "tushare" / "namechange"
    output_dir.mkdir(parents=True, exist_ok=True)

    import tushare

    try:
        pro = tushare.pro_api()
    except Exception as exc:
        print(f"ERROR: failed to init tushare API: {exc}")
        print("Set TUSHARE_TOKEN environment variable or configure tushare.")
        return 1

    stocks = _load_stock_basic(data_root)
    codes = sorted(stocks["stock_code"].unique())
    if args.stock_codes:
        requested = {normalize_stock_code(code) for code in args.stock_codes}
        codes = [code for code in codes if code in requested]
        missing = sorted(requested - set(codes))
        if missing:
            parser.error(f"stock code(s) not found in stock_basic: {', '.join(missing)}")
    total = len(codes)
    skipped = 0
    downloaded = 0
    errors = 0
    last_request_at: float | None = None
    minimum_interval = 60.0 / args.requests_per_minute if args.requests_per_minute else 0.0

    print(f"Downloading namechange data for {total} stocks to {output_dir}")

    for i, code in enumerate(codes, 1):
        # tushare uses exchange-prefixed codes like 000001.SZ
        parts = code.split(".")
        if len(parts) != 2:
            print(f"  [{i}/{total}] {code} — ERROR: invalid normalized stock code")
            errors += 1
            skipped += 1
            continue
        # Tushare uses uppercase exchange suffixes, e.g. 000001.SZ.
        ts_code = f"{parts[1].upper()}.{parts[0].upper()}"
        file_name = f"{code.replace('.', '_')}.parquet"
        output_path = output_dir / file_name

        if _valid_history_file(output_path):
            skipped += 1
            if i % 200 == 0:
                print(f"  [{i}/{total}] {code} — already exists, skipped")
            continue
        if output_path.exists():
            print(f"  [{i}/{total}] {code} — existing history invalid; refetching")

        if last_request_at is not None and minimum_interval:
            delay = minimum_interval - (time.monotonic() - last_request_at)
            if delay > 0:
                time.sleep(delay)
        last_request_at = time.monotonic()
        try:
            df = pro.namechange(
                ts_code=ts_code,
                fields="ts_code,name,start_date,end_date,ann_date,change_reason",
            )
        except Exception as exc:
            print(f"  [{i}/{total}] {code} ({ts_code}) — ERROR: {exc}")
            errors += 1
            skipped += 1
            continue

        if df is None or df.empty:
            print(
                f"  [{i}/{total}] {code} ({ts_code}) — ERROR: "
                "no auditable namechange history returned"
            )
            errors += 1
            skipped += 1
            continue

        # Ensure numeric exchange code for file name
        df["stock_code"] = code
        start = pd.to_datetime(df["start_date"], errors="coerce")
        announced = pd.to_datetime(
            df.get("ann_date", pd.Series(pd.NaT, index=df.index)), errors="coerce",
        )
        df["ann_date_imputed"] = announced.isna()
        df["ann_date"] = announced.fillna(start).dt.strftime("%Y%m%d")
        writing_path = output_path.with_suffix(".parquet.writing")
        try:
            df.to_parquet(writing_path, index=False)
            if not _valid_history_file(writing_path):
                raise ValueError("downloaded history is empty or missing required columns")
            os.replace(writing_path, output_path)
        except Exception as exc:
            writing_path.unlink(missing_ok=True)
            print(f"  [{i}/{total}] {code} — ERROR: failed to write parquet: {exc}")
            errors += 1
            skipped += 1
            continue
        downloaded += 1
        print(f"  [{i}/{total}] {code} — downloaded ({len(df)} name changes)")

    print(
        f"\nDone. Downloaded: {downloaded}, Skipped: {skipped}, "
        f"Errors: {errors}, Total: {total}"
    )
    # A complete no-op is successful only when every requested file already
    # exists. Empty/None API results are not auditable histories and therefore
    # fail closed instead of being reported as a successful skipped stock.
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
