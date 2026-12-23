from __future__ import annotations

from short_alpha_admission.infrastructure.files import canonical_json_dumps

import argparse
import json
import os
from pathlib import Path

from short_alpha_admission.commands._common import (
    emit_plan, project_root, resolve_app_config, resolve_runtime_paths,
)
from short_alpha_admission.config import config_payload, config_sha256, resolved_trade_date
from short_alpha_admission.config.passport_verify import enforce_admission_passport
from short_alpha_admission.infrastructure.paths import canonical_output_root
from short_alpha_admission.plugins.configs import run_config
from short_alpha_admission.workflows.daily import daily_exit_code, run_daily


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the complete unified portfolio workflow")
    parser.add_argument("--date", help="trade date; defaults to the latest completed session")
    parser.add_argument(
        "--portfolio-release",
        help="FPE release JSON, or a root containing trade_date=YYYY-MM-DD partitions",
    )
    parser.add_argument(
        "--portfolio-approval",
        help="approval JSON, or a root containing trade_date=YYYY-MM-DD partitions",
    )
    parser.add_argument("--set", action="append", default=[], metavar="PATH=VALUE")
    parser.add_argument("--passport", help="strategy-evaluation strategy/portfolio passport JSON (fail-closed)")
    parser.add_argument("--passport-preset", help="optional preset name required in strategy passport")
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args(argv)

    app, sources = resolve_app_config(args.set)
    project = project_root()
    trade_date = resolved_trade_date(args.date, app.paths.data_root)
    portfolio = resolve_runtime_paths(
        run_config(app.daily.portfolio_profile, project_root=project), app,
    )
    release_text = (
        args.portfolio_release
        or os.environ.get("SAA_PORTFOLIO_RELEASE")
        or os.environ.get("SAA_PORTFOLIO_RELEASE_ROOT")
    )
    approval_text = (
        args.portfolio_approval
        or os.environ.get("SAA_PORTFOLIO_APPROVAL")
        or os.environ.get("SAA_PORTFOLIO_RELEASE_ROOT")
    )
    sources["cli"] = {key: value for key, value in {
        "date": args.date,
        "portfolio_release": args.portfolio_release,
        "portfolio_approval": args.portfolio_approval,
        "passport": args.passport,
        "passport_preset": args.passport_preset,
    }.items() if value is not None}
    passport_ok, passport_payload = enforce_admission_passport(
        args.passport or os.environ.get("SAA_ADMISSION_PASSPORT"),
        expected_preset=args.passport_preset,
    )
    if not passport_ok:
        print(canonical_json_dumps(passport_payload, ensure_ascii=False, sanitize_non_finite=True))
        return 2
    if args.plan:
        root = canonical_output_root(project)
        return emit_plan(
            command="daily", config=app, sources=sources, trade_date=trade_date,
            runtime_configs=[{
                "config_id": app.daily.portfolio_profile,
                "config_sha256": config_sha256(portfolio),
                "resolved_config": config_payload(portfolio),
            }],
            targets=[
                str(root / "daily" / f"trade_date={trade_date}"),
                str(root / "paper" / app.daily.portfolio_book),
                str(root / "reviews" / "daily" / f"trade_date={trade_date}"),
            ],
            stages=[
                "trading_day_and_catchup", "portfolio_contract", "data_refresh",
                "regime", "portfolio_paper", "account_risk_projection",
                "portfolio_check", "rolling_review", "daily_index_and_alerts",
            ],
        )
    if not release_text or not approval_text:
        parser.error(
            "unified daily requires --portfolio-release/--portfolio-approval "
            "or SAA_PORTFOLIO_RELEASE_ROOT"
        )
    manifest = run_daily(
        app, trade_date, sources,
        portfolio_release_path=Path(release_text),
        portfolio_approval_path=Path(approval_text),
    )
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    print(canonical_json_dumps({"status": payload["status"], "manifest": str(manifest)},
                     ensure_ascii=False, indent=2, sanitize_non_finite=True))
    return daily_exit_code(manifest)


if __name__ == "__main__":
    raise SystemExit(main())
