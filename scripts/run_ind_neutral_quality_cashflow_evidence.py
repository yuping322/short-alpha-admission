#!/usr/bin/env python3
"""Replay and report the quality cash-flow candidate against the current live roster."""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

import pandas as pd

from short_alpha_admission.artifacts.store import validate_run_id
from short_alpha_admission.commands._common import (
    generated_run_id,
    project_root,
    resolve_app_config,
    resolve_runtime_paths,
)
from short_alpha_admission.config import config_sha256
from short_alpha_admission.infrastructure.paths import canonical_output_root
from short_alpha_admission.plugins.configs import run_config
from short_alpha_admission.workflows.admission import exit_code_for_run, run_registered
from short_alpha_admission_extensions.research.candidate_admission_evidence import (
    analyze_admission_run,
    write_evidence_bundle,
)
from short_alpha_admission_extensions.strategies.ind_neutral_quality_cashflow_20d import (
    ADMISSION_PROFILE,
    OVERLAP_SHADOW_IDS,
    STRATEGY_ID,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--run-id")
    parser.add_argument("--skip-admission", action="store_true", help="Only analyze a completed replay")
    parser.add_argument("--factors", type=Path, help="CSV with trade_date and the five daily factors")
    parser.add_argument("--output", type=Path, help="Output directory for the report and JSON")
    args = parser.parse_args(argv)
    if args.skip_admission and not args.run_id:
        parser.error("--skip-admission requires --run-id")
    if args.run_id:
        try:
            validate_run_id(args.run_id)
        except ValueError as exc:
            parser.error(str(exc))
    factors = pd.read_csv(args.factors, parse_dates=["trade_date"], index_col="trade_date") if args.factors else None

    project = project_root()
    app, _ = resolve_app_config([])
    runtime = resolve_runtime_paths(run_config(ADMISSION_PROFILE, project_root=project), app)
    runtime = replace(runtime, start=args.start or runtime.start, end=args.end or runtime.end)
    run_id = args.run_id or generated_run_id("admission", runtime.end or runtime.start, config_sha256(runtime))
    output_root = canonical_output_root(project)
    run_dir = output_root / "runs" / run_id
    if not args.skip_admission:
        run_dir = run_registered(
            root=project,
            project_root=project,
            strategy_ids=None,
            start=runtime.start,
            end=runtime.end,
            output_root=output_root / "runs",
            run_id=run_id,
            config=runtime,
            all_scenarios=True,
        )
    if not (run_dir / "manifest.json").is_file():
        print(f"admission manifest not found: {run_dir}", file=sys.stderr)
        return 2
    # NO_DECISION (exit 4) is a review outcome. The completed replay still
    # contains the standalone artifacts needed to assess a SHADOW candidate.
    code = exit_code_for_run(run_dir)
    if code not in (0, 4):
        print(f"admission run {run_id} exited {code}; see {run_dir}", file=sys.stderr)
        return code

    live = run_config("live_low_turnover_v1", project_root=project)
    engines = tuple(row.strategy_id for row in live.allocations if row.enabled and row.allocation > 0)
    try:
        report = analyze_admission_run(
            run_dir,
            candidate_id=STRATEGY_ID,
            engine_ids=engines,
            shadow_ids=OVERLAP_SHADOW_IDS,
            factors=factors,
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"admission run {run_id} cannot be analyzed: {exc}", file=sys.stderr)
        return 2
    output = args.output or (output_root / "evidence" / STRATEGY_ID)
    write_evidence_bundle(report, output_dir=output)
    print(output / "GATE3_OVERLAP_REPORT.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
