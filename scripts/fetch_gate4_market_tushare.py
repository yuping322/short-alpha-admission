"""Fetch A-share daily + daily_basic by trade_date for Gate 4 factor panels.

Appends to ``data/stocks/stock_daily_full.parquet`` and
``data/tushare/daily_basic/all_daily_basic.parquet``. Resumes via checkpoint file.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

import pandas as pd
import tushare as ts

from short_alpha_admission.data import normalize_stock_code


def _token() -> str:
    for key in ("TUSHARE_TOKEN", "ANALYSIS_TUSHARE_TOKEN"):
        value = os.environ.get(key, "").strip()
        if value:
            return value
    env = Path(".env")
    if env.is_file():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("TUSHARE_TOKEN="):
                return line.split("=", 1)[1].strip().strip("'\"")
    raise RuntimeError("TUSHARE_TOKEN missing")


def _open_days(data_root: Path, start: str, end: str) -> list[pd.Timestamp]:
    cal = data_root / "tushare/trade_cal/all.parquet"
    if not cal.is_file():
        raise FileNotFoundError(f"missing {cal}; run run_slow_data_backfill bootstrap first")
    frame = pd.read_parquet(cal)
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    mask = (
        frame["is_open"].eq(1)
        & frame["trade_date"].ge(pd.Timestamp(start))
        & frame["trade_date"].le(pd.Timestamp(end))
    )
    return sorted(frame.loc[mask, "trade_date"].dt.normalize().unique().tolist())


def _append_parquet(path: Path, chunk: pd.DataFrame, key: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        old = pd.read_parquet(path)
        merged = pd.concat([old, chunk], ignore_index=True)
        merged = merged.drop_duplicates(key, keep="last")
    else:
        merged = chunk.drop_duplicates(key, keep="last")
    tmp = path.with_suffix(".parquet.writing")
    merged.to_parquet(tmp, index=False)
    os.replace(tmp, path)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-root", type=Path, default=Path("data"))
    parser.add_argument("--start", default="2019-01-01")
    parser.add_argument("--end", default="2026-12-05")
    parser.add_argument("--sleep", type=float, default=0.35)
    parser.add_argument("--checkpoint", type=Path, default=Path("var/logs/gate4_fetch_checkpoint.json"))
    args = parser.parse_args()
    pro = ts.pro_api(_token(), timeout=60)
    days = _open_days(args.data_root, args.start, args.end)
    done: set[str] = set()
    if args.checkpoint.is_file():
        payload = json.loads(args.checkpoint.read_text(encoding="utf-8"))
        done = set(payload.get("done_dates", []))
    stock_path = args.data_root / "stocks/stock_daily_full.parquet"
    basic_path = args.data_root / "tushare/daily_basic/all_daily_basic.parquet"
    pending = [d for d in days if d.strftime("%Y-%m-%d") not in done]
    print(json.dumps({"open_days": len(days), "pending": len(pending), "done": len(done)}, ensure_ascii=False), flush=True)
    for index, day in enumerate(pending, start=1):
        ymd = day.strftime("%Y%m%d")
        iso = day.strftime("%Y-%m-%d")
        for attempt in range(5):
            try:
                bars = pro.daily(trade_date=ymd)
                basic = pro.daily_basic(trade_date=ymd, fields="ts_code,trade_date,close,turnover_rate,turnover_rate_f,volume_ratio,pe,pe_ttm,pb,ps,ps_ttm,dv_ratio,dv_ttm,total_share,float_share,free_share,total_mv,circ_mv")
                break
            except Exception as exc:  # noqa: BLE001 - vendor errors are heterogeneous
                if attempt >= 4:
                    raise
                time.sleep(5 * (attempt + 1))
                continue
        if bars is not None and not bars.empty:
            stock = bars.rename(columns={"ts_code": "stock_code_raw"}).copy()
            stock["stock_code"] = stock["stock_code_raw"].map(normalize_stock_code)
            stock["trade_date"] = pd.to_datetime(stock["trade_date"], format="%Y%m%d", errors="coerce")
            stock["pct_change"] = pd.to_numeric(stock["pct_chg"], errors="coerce")
            stock["close"] = pd.to_numeric(stock["close"], errors="coerce")
            stock["open"] = pd.to_numeric(stock["open"], errors="coerce")
            stock["high"] = pd.to_numeric(stock["high"], errors="coerce")
            stock["low"] = pd.to_numeric(stock["low"], errors="coerce")
            stock["volume_shares"] = pd.to_numeric(stock["vol"], errors="coerce")
            stock["amount_cny"] = pd.to_numeric(stock["amount"], errors="coerce") * 1000.0
            cols = [
                "stock_code", "trade_date", "open", "high", "low", "close",
                "volume_shares", "amount_cny", "pct_change",
            ]
            chunk = stock[[c for c in cols if c in stock.columns]].dropna(subset=["stock_code", "trade_date", "close"])
            if not chunk.empty:
                _append_parquet(stock_path, chunk, ["stock_code", "trade_date"])
        if basic is not None and not basic.empty:
            basic = basic.copy()
            basic["stock_code"] = basic["ts_code"].map(normalize_stock_code)
            basic["trade_date"] = pd.to_datetime(basic["trade_date"], format="%Y%m%d", errors="coerce")
            for column in ("pb", "circ_mv", "pe", "turnover_rate"):
                if column in basic.columns:
                    basic[column] = pd.to_numeric(basic[column], errors="coerce")
            keep = [c for c in ["stock_code", "trade_date", "pb", "circ_mv", "pe", "turnover_rate"] if c in basic.columns]
            chunk = basic[keep].dropna(subset=["stock_code", "trade_date"])
            if not chunk.empty:
                _append_parquet(basic_path, chunk, ["stock_code", "trade_date"])
        done.add(iso)
        args.checkpoint.parent.mkdir(parents=True, exist_ok=True)
        args.checkpoint.write_text(
            json.dumps({"done_dates": sorted(done), "last": iso, "count": len(done)}, indent=2) + "\n",
            encoding="utf-8",
        )
        if index % 25 == 0 or index == len(pending):
            print(f"gate4 fetch {index}/{len(pending)} last={iso}", flush=True)
        time.sleep(args.sleep)
    print(json.dumps({"status": "complete", "days": len(done)}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()