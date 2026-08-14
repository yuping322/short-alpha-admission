from __future__ import annotations

import argparse
import os
from pathlib import Path

from short_alpha_admission.infrastructure.paths import canonical_output_root, resolve_project_path
from short_alpha_admission.plugins.resources import extension_resource
from short_alpha_admission.workflows.admission import exit_code_for_run, run_registered


def main(argv: list[str] | None = None) -> int:
    project = Path(os.environ.get("SAA_PROJECT_ROOT", Path.cwd())).expanduser().resolve()
    parser = argparse.ArgumentParser(description="Run registered short-alpha strategies singly or as a portfolio")
    parser.add_argument("--strategies", help="comma-separated explicit override; default uses all ACTIVE and SHADOW strategies in the roster")
    parser.add_argument("--weights", help="comma-separated strategy_id=weight pairs")
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--cost", type=float)
    parser.add_argument("--capital-base-cny", type=float)
    parser.add_argument("--min-amount-cny", type=float)
    parser.add_argument("--max-open-gap", type=float)
    parser.add_argument("--participation-rate", type=float)
    parser.add_argument("--run-id", default="multi_admission_latest")
    parser.add_argument("--output-root", default=str(canonical_output_root(project) / "runs"))
    parser.add_argument("--config", default=str(extension_resource("config", "paper_roster_v1.yaml")))
    parser.add_argument("--all-scenarios", action="store_true")
    args = parser.parse_args(argv)
    ids = [item.strip() for item in args.strategies.split(",") if item.strip()] if args.strategies else None
    result = run_registered(
        root=project, project_root=project, strategy_ids=ids, start=args.start, end=args.end,
        output_root=resolve_project_path(project, args.output_root), run_id=args.run_id, weights_text=args.weights,
        cost=args.cost, capital_base_cny=args.capital_base_cny,
        min_amount_cny=args.min_amount_cny, max_open_gap=args.max_open_gap,
        participation_rate=args.participation_rate,
        config_path=resolve_project_path(project, args.config) if args.config else None,
        all_scenarios=args.all_scenarios,
    )
    return exit_code_for_run(result)


if __name__ == "__main__":
    raise SystemExit(main())
