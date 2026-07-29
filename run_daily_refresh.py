#!/usr/bin/env python3
"""Refresh canonical daily data required by the forward paper book."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent
# The scheduler may keep market data outside an immutable runtime release.
# DailyRefresh writes to ``root / data`` while the paper provider receives the
# explicit ``SAA_DATA_ROOT`` path, so derive the refresh root from the same
# setting.  This keeps a successful refresh visible to the subsequent gate.
DATA_ROOT = Path(os.environ.get("SAA_DATA_ROOT", PROJECT / "data")).expanduser().resolve()
ROOT = DATA_ROOT.parent
SRC = PROJECT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from short_alpha_admission.refresh import DailyRefresh, TushareDailySource
from short_alpha_admission.refresh.orchestrator import CORE_DATASETS, EXTENDED_DATASETS
from short_alpha_admission.refresh.sources import AkshareLHBSource, AksharePCRSource, EmbeddedE5CFactorSource, RoutedSource


def _token() -> str:
    token = os.environ.get("TUSHARE_TOKEN", "").strip()
    if token:
        return token
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == "TUSHARE_TOKEN":
                return value.strip().strip("'\"")
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description="Refresh core daily paper data from Tushare")
    parser.add_argument("command", choices=["refresh", "verify"])
    parser.add_argument("--trade-date", required=True)
    parser.add_argument("--only", help="comma-separated core datasets")
    parser.add_argument("--with-extended", action="store_true", help="also refresh PCR and validate/recompute the E5c artifact")
    parser.add_argument("--resume", action="store_true", help="rerun safely after a partial failure; published T rows are merged idempotently")
    args = parser.parse_args()
    selected = tuple(item.strip() for item in args.only.split(",") if item.strip()) if args.only else CORE_DATASETS + (EXTENDED_DATASETS if args.with_extended else ())
    invalid = sorted(set(selected) - set(CORE_DATASETS) - set(EXTENDED_DATASETS))
    if invalid:
        parser.error(f"unsupported core datasets: {', '.join(invalid)}")
    tushare_datasets = set(selected) & (set(CORE_DATASETS) - {"lhb_detail_summary"})
    routes = {}
    if tushare_datasets:
        token = _token()
        if not token:
            parser.error("TUSHARE_TOKEN is required in the environment or project .env")
        import tushare as ts
        # Tushare's default client timeout is effectively unbounded in some SDK
        # versions. Keep the source call bounded even before the scheduler's
        # process-level timeout is reached.
        tushare = TushareDailySource(ts.pro_api(token, timeout=60))
        routes.update({dataset: tushare for dataset in tushare_datasets})
    if "lhb_detail_summary" in selected:
        routes["lhb_detail_summary"] = AkshareLHBSource()
    if "industry_pit" in selected:
        routes["industry_pit"] = tushare
    if "option_pcr" in selected:
        routes["option_pcr"] = AksharePCRSource()
    if "e5c_factor_cache" in selected:
        routes["e5c_factor_cache"] = EmbeddedE5CFactorSource(ROOT)
    result = DailyRefresh(ROOT, RoutedSource(routes)).run(
        args.trade_date, datasets=selected, publish=args.command == "refresh",
    )
    print(result.source_status.to_csv(index=False), end="")
    print(f"status={result.status} artifact={result.output_dir}")
    return 0 if result.status == "DATA_READY" else 2


if __name__ == "__main__":
    raise SystemExit(main())
