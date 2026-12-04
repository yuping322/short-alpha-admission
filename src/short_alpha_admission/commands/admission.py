from __future__ import annotations

import argparse

from dataclasses import replace

from short_alpha_admission.commands._common import (
    add_common_arguments, emit_plan, generated_run_id, project_root, resolve_app_config,
    resolve_runtime_paths,
)
from short_alpha_admission.config import config_payload, config_sha256
from short_alpha_admission.infrastructure.paths import canonical_output_root
from short_alpha_admission.plugins.configs import run_config
from short_alpha_admission.workflows.admission import exit_code_for_run, run_registered


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the configured admission evidence workflow")
    parser.add_argument("--profile", help="Python admission preset ID")
    parser.add_argument("--run-id")
    parser.add_argument("--start")
    parser.add_argument("--end")
    add_common_arguments(parser)
    args = parser.parse_args(argv)

    app, sources = resolve_app_config(args.set)
    project = project_root()
    profile_id = args.profile or app.admission.profile
    runtime = resolve_runtime_paths(run_config(profile_id, project_root=project), app)
    start = args.start or runtime.start
    end = args.end or runtime.end
    runtime = replace(runtime, start=start, end=end)
    identity = config_sha256(runtime)
    run_id = args.run_id or generated_run_id("admission", end or start, identity)
    sources["cli"] = {
        key: value for key, value in {
            "profile": args.profile, "run_id": args.run_id,
            "start": args.start, "end": args.end,
        }.items() if value is not None
    }
    if args.plan:
        return emit_plan(
            command="admission", config=app, sources=sources, trade_date=end,
            runtime_configs=[{
                "config_id": profile_id, "config_sha256": identity,
                "resolved_config": config_payload(runtime),
            }],
            targets=[str(canonical_output_root(project) / "runs" / run_id)],
            stages=["preflight", "signals", "execution_simulation", "admission_evidence"],
        )
    result = run_registered(
        root=project, project_root=project, strategy_ids=None,
        start=start, end=end, output_root=canonical_output_root(project) / "runs",
        run_id=run_id, config=runtime, all_scenarios=app.admission.all_scenarios,
    )
    print(result)
    return exit_code_for_run(result)


if __name__ == "__main__":
    raise SystemExit(main())
