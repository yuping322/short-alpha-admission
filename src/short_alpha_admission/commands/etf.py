"""SAA entry point for importing and researching ETF target-weight sleeves."""

from __future__ import annotations

import argparse
from datetime import datetime
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from short_alpha_admission.etf.evidence import import_etf_runs
from short_alpha_admission.etf.research import run_research
from short_alpha_admission.etf.sources import acquire


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="short-alpha-admission etf")
    sub = parser.add_subparsers(dest="operation", required=True)
    download = sub.add_parser("fetch", help="freeze a Tushare data snapshot")
    download.add_argument("--start", required=True)
    download.add_argument("--end", required=True)
    download.add_argument("--output", type=Path, required=True)
    research = sub.add_parser("backtest", help="run both defense strategies and write research evidence")
    research.add_argument("--source", type=Path, required=True)
    research.add_argument("--start", default="2020-01-01")
    research.add_argument("--end", required=True)
    research.add_argument("--stock-returns", type=Path)
    research.add_argument("--output", type=Path, required=True)
    imported = sub.add_parser("import-runs", help="ingest immutable ETF admission research runs")
    imported.add_argument("runs", type=Path, nargs="+")
    imported.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.operation == "fetch":
            acquire(os.environ.get("TUSHARE_TOKEN", ""), args.start, args.end, args.output)
        elif args.operation == "backtest":
            run_research(args.source, args.output, args.start, args.end, args.stock_returns)
        else:
            now = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
            import_etf_runs(args.runs, args.output, now)
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"ETF research error: {exc}\n")
    print(args.output)
    return 0
