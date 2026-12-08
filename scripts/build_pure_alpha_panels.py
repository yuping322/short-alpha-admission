"""Build ``var/pure_alpha_panels`` for Gate 3 / Gate 4 (engines, benchmarks, factors)."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import pandas as pd

from short_alpha_admission_extensions.research.panels import (
    engines_from_standalone,
    fetch_benchmarks_tushare,
    five_factors_from_local_data,
    write_panel_bundle,
)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path("var/pure_alpha_panels"))
    parser.add_argument("--start", default="2019-01-01")
    parser.add_argument("--end", default="2026-12-08")
    parser.add_argument(
        "--admission-pnl",
        type=Path,
        help="standalone_strategy_daily_pnl.parquet from an admission run",
    )
    parser.add_argument(
        "--data-root",
        type=Path,
        help="Mounted SAA release root with stocks/ and tushare/daily_basic/",
    )
    parser.add_argument("--scenario-id", default=None, help="Required when admission parquet has multiple scenarios")
    args = parser.parse_args()
    project_root = Path(__file__).resolve().parents[1]
    token = os.environ.get("TUSHARE_TOKEN", "")
    benchmarks = fetch_benchmarks_tushare(token, args.start, args.end)
    engines = None
    if args.admission_pnl is not None:
        engines = engines_from_standalone(
            args.admission_pnl,
            scenario_id=args.scenario_id,
            project_root=project_root,
        )
    factors = None
    if args.data_root is not None:
        factors = five_factors_from_local_data(
            args.data_root,
            args.start,
            args.end,
            market_factors=benchmarks,
        )
    write_panel_bundle(
        args.output,
        engines=engines,
        benchmarks=benchmarks,
        factors=factors,
        manifest_extra={
            "start": args.start,
            "end": args.end,
            "admission_pnl": str(args.admission_pnl) if args.admission_pnl else None,
            "data_root": str(args.data_root) if args.data_root else None,
        },
    )
    print(
        pd.Series({
            "engines": 0 if engines is None else engines.shape[1],
            "benchmark_days": len(benchmarks),
            "factor_days": 0 if factors is None else len(factors),
        }).to_json(force_ascii=False),
    )


if __name__ == "__main__":
    main()