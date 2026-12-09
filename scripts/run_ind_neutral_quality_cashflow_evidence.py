#!/usr/bin/env python3
"""Run Tushare admission replay for ind_neutral_quality_cashflow_20d_v1 and emit Gate 3 / overlap evidence.

Requires local ``data/`` (Tushare refresh) and ``SAA_PROJECT_ROOT`` / project checkout.

Example (lockbox-aligned window):

  export TUSHARE_TOKEN=...
  export SAA_PROJECT_ROOT=/path/to/short-alpha-admission
  python scripts/run_ind_neutral_quality_cashflow_evidence.py \\
    --start 2024-03-01 --end 2026-12-07

Optional five-factor panel for Gate 4 (columns: MKT,SMB,HML,MOM,LOWVOL; index trade_date):

  python scripts/run_ind_neutral_quality_cashflow_evidence.py --factors var/research/five_factor_daily.csv
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

from short_alpha_admission.commands._common import generated_run_id, project_root, resolve_app_config
from short_alpha_admission.config import config_sha256
from short_alpha_admission.infrastructure.paths import canonical_output_root
from short_alpha_admission.plugins.configs import run_config
from short_alpha_admission.workflows.admission import exit_code_for_run, run_registered

from short_alpha_admission_extensions.research.candidate_admission_evidence import (
    IND_NEUTRAL_QCF_ADMISSION_PROFILE,
    IND_NEUTRAL_QCF_CANDIDATE_ID,
    analyze_admission_run,
    live_low_turnover_active_strategy_ids,
    write_evidence_bundle,
)


def _load_factors(path: Path | None):
    if path is None or not path.is_file():
        return None
    import pandas as pd

    frame = pd.read_csv(path)
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    return frame.set_index("trade_date")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Admission + Gate3/overlap evidence for ind_neutral_quality_cashflow_20d_v1")
    parser.add_argument("--start", default="2024-03-01")
    parser.add_argument("--end", default="2026-12-07")
    parser.add_argument("--run-id", default="")
    parser.add_argument("--skip-admission", action="store_true", help="Only analyze an existing run directory")
    parser.add_argument("--factors", type=Path, default=None, help="Optional CSV for Gate 4 five-factor panel")
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Evidence output dir (default: var/evidence/ind_neutral_quality_cashflow_20d_v1)",
    )
    args = parser.parse_args(argv)

    project = project_root()
    profile_id = IND_NEUTRAL_QCF_ADMISSION_PROFILE
    runtime = run_config(profile_id, project_root=project)
    start, end = args.start, args.end
    runtime = replace(runtime, start=start, end=end)
    identity = config_sha256(runtime)
    run_id = args.run_id.strip() or generated_run_id("admission", end, identity)
    run_dir = canonical_output_root(project) / "runs" / run_id

    if not args.skip_admission:
        app, _sources = resolve_app_config([])
        result = run_registered(
            root=project,
            project_root=project,
            strategy_ids=None,
            start=start,
            end=end,
            output_root=canonical_output_root(project) / "runs",
            run_id=run_id,
            config=runtime,
            # Gate 3 / stress-cost evidence needs both VWAP cost scenarios from the profile.
            all_scenarios=True,
        )
        print(json.dumps(result, ensure_ascii=False, default=str))
        code = exit_code_for_run(result)
        if code != 0:
            print(
                f"admission run {run_id} exited {code}; analyze step skipped",
                file=sys.stderr,
            )
            return code

    if not run_dir.is_dir():
        print(f"run directory not found: {run_dir}", file=sys.stderr)
        return 2

    engines = live_low_turnover_active_strategy_ids(project)
    report = analyze_admission_run(
        run_dir,
        candidate_id=IND_NEUTRAL_QCF_CANDIDATE_ID,
        engine_ids=engines,
    )
    factors = _load_factors(args.factors)
    if factors is not None:
        from short_alpha_admission_extensions.research.candidate_admission_evidence import evaluate_candidate_gates
        from short_alpha_admission_extensions.research.candidate_admission_evidence import load_standalone_daily

        daily = load_standalone_daily(run_dir)
        candidate_rows = daily.loc[daily["strategy_id"].astype(str).eq(IND_NEUTRAL_QCF_CANDIDATE_ID)]
        gate_with_factors = evaluate_candidate_gates(
            candidate_rows,
            daily,
            engines,
            scenario_id=report["primary_scenario"],
            stress_scenario_id=report["stress_scenario"],
            cost_bps=20,
            stress_cost_bps=25,
            factors=factors,
        )
        report["pure_alpha_gate"] = gate_with_factors

    output_dir = args.output or (project / "var" / "evidence" / IND_NEUTRAL_QCF_CANDIDATE_ID)
    import_pkg = (
        project
        / "extensions/src/short_alpha_admission_extensions/resources/strategy_cards"
        / f"{IND_NEUTRAL_QCF_CANDIDATE_ID}_import_package"
    )
    write_evidence_bundle(report, output_dir=output_dir, import_package_dir=import_pkg)

    summary = {
        "run_id": run_id,
        "run_dir": str(run_dir),
        "pure_alpha_verdict": report["pure_alpha_gate"]["verdict"],
        "gate3_pass": report["gate3_residual_dispersion"].get("pass"),
        "evidence_dir": str(output_dir),
        "import_package": str(import_pkg),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())