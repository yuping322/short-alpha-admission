#!/usr/bin/env python3
"""Fetch and validate Tushare's point-in-time A/H comparisons for SAA research."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from scripts.research_cross_asset_candidates import _tushare_raw
from short_alpha_admission.data import normalize_stock_code
from short_alpha_admission_extensions.commands.data_refresh import _token

COLUMNS = "ts_code,hk_code,trade_date,close,hk_close,ah_comparison"
TUSHARE_START = pd.Timestamp("2025-08-12")


def normalize_quotes(raw: pd.DataFrame, day: str) -> pd.DataFrame:
    if raw.empty:
        return pd.DataFrame()
    if len(raw) >= 1000 or not raw.trade_date.eq(day).all():
        raise ValueError(f"A/H snapshot {day} was truncated or contains another quote date")
    data = raw.rename(columns={"close": "a_close", "hk_close": "h_close", "ah_comparison": "ah_ratio"}).copy()
    data["stock_code"] = data.ts_code.map(normalize_stock_code)
    data["trade_date"] = pd.to_datetime(data.trade_date, format="%Y%m%d")
    data = data[["stock_code", "hk_code", "trade_date", "a_close", "h_close", "ah_ratio"]]
    numeric = ["a_close", "h_close", "ah_ratio"]
    data[numeric] = data[numeric].apply(pd.to_numeric, errors="coerce")
    data = data.loc[data[numeric].gt(0).all(axis=1)].copy()
    implied_fx = data.a_close.div(data.h_close * data.ah_ratio)
    if not implied_fx.between(0.65, 1.20).all() or data.duplicated(["stock_code", "trade_date"]).any():
        raise ValueError(f"A/H snapshot {day} has inconsistent currency units or duplicate A shares")
    return data


def acquire(root: Path, start: str, end: str, output: Path) -> None:
    token = _token(root)
    if not token:
        raise ValueError("a configured Tushare credential is required for historical A/H quotes")
    start_date, end_date = pd.Timestamp(start), pd.Timestamp(end)
    if start_date < TUSHARE_START or end_date < start_date:
        raise ValueError("Tushare A/H date range must start on or after 2025-08-12 and end after the start")
    sse = set()
    hk = set()
    start_key, end_key = (ts.strftime("%Y%m%d") for ts in (start_date, end_date))
    for api, params, target in (("trade_cal", {"exchange": "SSE"}, sse), ("hk_tradecal", {}, hk)):
        dates = _tushare_raw(token, api, "cal_date,is_open", start_date=start_key, end_date=end_key, **params)
        target.update(dates.loc[pd.to_numeric(dates.is_open, errors="coerce").eq(1), "cal_date"].astype(str))
    joint_sessions = sorted(sse & hk)
    if not joint_sessions:
        raise ValueError("no jointly verified mainland and Hong Kong sessions in the requested range")
    parts, missing = [], []
    for day in joint_sessions:
        data = normalize_quotes(_tushare_raw(token, "stk_ah_comparison", COLUMNS, trade_date=day), day)
        if data.empty:
            missing.append(day)
        else:
            parts.append(data)
    if not parts:
        raise ValueError(f"no valid A/H quotes in {len(joint_sessions)} joint trading sessions")
    quotes = pd.concat(parts, ignore_index=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    stage = output.with_suffix(".tmp.parquet")
    quotes.to_parquet(stage, index=False)
    stage.replace(output)
    output.with_suffix(".coverage.json").write_text(json.dumps({
        "api": "stk_ah_comparison",
        "start": start,
        "end": end,
        "joint_sessions": len(joint_sessions),
        "missing_sessions": missing,
        "paired_quote_rows": len(quotes),
    }, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    acquire(args.root, args.start, args.end, args.output or args.root / "data/research/ah_share_comparison.parquet")


if __name__ == "__main__":
    main()
