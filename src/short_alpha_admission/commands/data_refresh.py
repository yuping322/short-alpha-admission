from __future__ import annotations

from short_alpha_admission.infrastructure.files import canonical_json_dumps

import argparse

from short_alpha_admission.commands._common import (
    emit_plan, project_root, resolve_app_config, resolve_runtime_paths,
)
from short_alpha_admission.config import config_payload, config_sha256, resolved_trade_date
from short_alpha_admission.infrastructure.paths import data_release_root
from short_alpha_admission.plugins.configs import run_config
from short_alpha_admission.workflows.data_refresh import run_refresh


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Refresh and publish immutable strategy data")
    parser.add_argument("--date", help="trade date; defaults to the latest completed session")
    parser.add_argument("--profile", help="Python preset ID; defaults to the unified portfolio")
    parser.add_argument("--set", action="append", default=[], metavar="PATH=VALUE")
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args(argv)

    app, sources = resolve_app_config(args.set)
    project = project_root()
    date = resolved_trade_date(args.date, app.paths.data_root)
    profile_ids = [args.profile or app.daily.portfolio_profile]
    runtimes = [
        resolve_runtime_paths(run_config(profile_id, project_root=project), app)
        for profile_id in profile_ids
    ]
    if args.plan:
        return emit_plan(
            command="data-refresh", config=app, sources=sources, trade_date=date,
            runtime_configs=[{
                "config_id": profile_id, "config_sha256": config_sha256(runtime),
                "resolved_config": config_payload(runtime),
            } for profile_id, runtime in zip(profile_ids, runtimes)],
            targets=[
                str(data_release_root(project) / f"trade_date={date}" / f"config={config_sha256(runtime)}")
                for runtime in runtimes
            ],
            stages=["gap_detection", "source_refresh", "slow_pit_refresh", "publish", "verify"],
        )
    result = run_refresh(date=date, profile_ids=profile_ids, app=app)
    print(canonical_json_dumps(result, ensure_ascii=False, indent=2, default=str, sanitize_non_finite=True))
    return 0 if result["status"] in {"COMPLETE", "SKIPPED"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
