#!/usr/bin/env python3
"""Download tushare namechange data for all A-share stocks.

Produces per-stock parquet files under ``data/tushare/namechange/`` for use
by the PIT ST flag reconstruction module (``pit_st.py``).

Usage
-----
    PYTHONPATH=src .venv/bin/python pull_namechange_data.py

Requires a valid tushare API token set via environment variable
``TUSHARE_TOKEN`` or the default tushare token configuration.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

SRC = Path(__file__).resolve().parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from short_alpha_admission.market_data.local_tushare import normalize_stock_code


def _load_stock_basic(root: Path) -> pd.DataFrame:
    path = root / "data" / "tushare" / "stock_basic" / "static.parquet"
    if not path.exists():
        print(f"ERROR: stock_basic not found at {path}")
        print("Run the stock_basic download first or place static.parquet manually.")
        sys.exit(1)
    df = pd.read_parquet(path, columns=["stock_code"])
    df["stock_code"] = df["stock_code"].map(normalize_stock_code)
    return df.dropna(subset=["stock_code"])


def main() -> int:
    root = Path(__file__).resolve().parent
    output_dir = root / "data" / "tushare" / "namechange"
    output_dir.mkdir(parents=True, exist_ok=True)

    import tushare

    try:
        pro = tushare.pro_api()
    except Exception as exc:
        print(f"ERROR: failed to init tushare API: {exc}")
        print("Set TUSHARE_TOKEN environment variable or configure tushare.")
        return 1

    stocks = _load_stock_basic(root)
    codes = sorted(stocks["stock_code"].unique())
    total = len(codes)
    skipped = 0
    downloaded = 0

    print(f"Downloading namechange data for {total} stocks to {output_dir}")

    for i, code in enumerate(codes, 1):
        # tushare uses exchange-prefixed codes like 000001.SZ
        parts = code.split(".")
        if len(parts) != 2:
            skipped += 1
            continue
        ts_code = f"{parts[1].upper()}.{parts[0].lower()}"
        # tushare uses uppercase suffix: 000001.SZ
        ts_code = f"{parts[1].upper()}.{parts[0].upper()}"
        file_name = f"{code.replace('.', '_')}.parquet"
        output_path = output_dir / file_name

        if output_path.exists():
            skipped += 1
            if i % 200 == 0:
                print(f"  [{i}/{total}] {code} — already exists, skipped")
            continue

        try:
            df = pro.namechange(
                ts_code=ts_code,
                fields="ts_code,name,start_date,end_date,ann_date,change_reason",
            )
        except Exception as exc:
            print(f"  [{i}/{total}] {code} ({ts_code}) — ERROR: {exc}")
            skipped += 1
            continue

        if df is None or df.empty:
            skipped += 1
            continue

        # Ensure numeric exchange code for file name
        df["stock_code"] = code
        df.to_parquet(output_path, index=False)
        downloaded += 1
        print(f"  [{i}/{total}] {code} — downloaded ({len(df)} name changes)")

    print(f"\nDone. Downloaded: {downloaded}, Skipped: {skipped}, Total: {total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
