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
from short_alpha_admission.plugins.configs import policy, run_config
from short_alpha_admission.workflows.paper import (
    book_status, ensure_python_book, profile_for_book, run_due_session,
)


def _session_exit_code(session: Path) -> int:
    manifest = json.loads((session / "manifest.json").read_text(encoding="utf-8"))
    return 0 if manifest.get("status") == "COMPLETE" else 3


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run or inspect one frozen Python-config paper book")
    parser.add_argument("--date", help="trade date; defaults to the latest completed session")
    parser.add_argument("--book", help="frozen Book ID; defaults to the unified portfolio Book")
    parser.add_argument("--portfolio-release", help="approved FPE portfolio_release.json")
    parser.add_argument("--portfolio-approval", help="approval receipt bound to the release")
    parser.add_argument("--passport", help="strategy-evaluation strategy/portfolio passport JSON (fail-closed)")
    parser.add_argument("--passport-preset", help="optional preset name required in strategy passport")
    parser.add_argument("--set", action="append", default=[], metavar="PATH=VALUE")
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args(argv)

    app, sources = resolve_app_config(args.set)
    project = project_root()
    date = resolved_trade_date(args.date, app.paths.data_root)
    book_id = args.book or app.daily.portfolio_book
    profile_id = profile_for_book(app, book_id)
    runtime = resolve_runtime_paths(run_config(profile_id, project_root=project), app)
    activation = policy(app.daily.activation_policy)
    book = canonical_output_root(project) / "paper" / book_id
    action = app.paper.action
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
    release_path = Path(release_text).expanduser().resolve() if release_text else None
    approval_path = Path(approval_text).expanduser().resolve() if approval_text else None
    sources["cli"] = {key: value for key, value in {
        "date": args.date, "book": args.book,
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
        return emit_plan(
            command="paper", config=app, sources=sources, trade_date=date,
            runtime_configs=[{
                "config_id": profile_id, "config_sha256": config_sha256(runtime),
                "resolved_config": config_payload(runtime),
            }],
            targets=[str(book), str(book / "sessions" / f"trade_date={date}")],
            stages=[action, "validate_frozen_contract", "preflight", "paper_session", "book_rollup"],
        )
    if action in {"init", "cutover"}:
        path, payload = ensure_python_book(
            project_root=project, app=app, runtime=runtime, profile_id=profile_id,
            book_id=book_id, trade_date=date, activation_policy=activation,
            cutover=action == "cutover",
            portfolio_release_path=release_path,
            portfolio_approval_path=approval_path,
        )
        print(canonical_json_dumps({"status": "COMPLETE", "book": str(path), "contract": payload},
                         ensure_ascii=False, indent=2, default=str, sanitize_non_finite=True))
        return 0
    if action == "check":
        result = book_status(book)
        print(canonical_json_dumps(result, ensure_ascii=False, indent=2, default=str, sanitize_non_finite=True))
        return 0 if str(result["status"]).startswith("READY") else 2
    effective_book_kind = app.paper.book_kind.upper() if action == "replay" else "FORWARD"
    effective_history_start = None
    if action == "replay":
        from datetime import date as _date, timedelta
        effective_history_start = (_date.fromisoformat(date) - timedelta(days=app.paper.history_days)).isoformat()
    if effective_book_kind == "FORWARD" and not (book / "book_config.json").is_file():
        raise RuntimeError(
            f"paper book is not initialized: {book}; use --set paper.action=cutover"
        )
    session = run_due_session(
        project_root=project, app=app, runtime=runtime, profile_id=profile_id,
        book_id=book_id, trade_date=date, activation_policy=activation,
        portfolio_release_path=release_path,
        portfolio_approval_path=approval_path,
        book_kind=effective_book_kind,
        history_start=effective_history_start,
    )
    print(session)
    return _session_exit_code(session)


if __name__ == "__main__":
    raise SystemExit(main())
