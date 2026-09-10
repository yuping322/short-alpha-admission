from __future__ import annotations

import argparse
import json

from short_alpha_admission.commands._common import emit_plan, project_root, resolve_app_config
from short_alpha_admission.infrastructure.paths import canonical_output_root
from short_alpha_admission.workflows.review import run_review


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the unified read-only review entry page")
    parser.add_argument("--run-id")
    parser.add_argument("--book")
    parser.add_argument("--open", action="store_true", dest="open_result")
    parser.add_argument("--set", action="append", default=[], metavar="PATH=VALUE")
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args(argv)

    app, sources = resolve_app_config(args.set)
    project = project_root()
    sources["cli"] = {key: value for key, value in {
        "run_id": args.run_id, "book": args.book,
        "open": True if args.open_result else None,
    }.items() if value is not None}
    if args.plan:
        target = canonical_output_root(project) / "reviews"
        return emit_plan(
            command="review", config=app, sources=sources, trade_date=None,
            targets=[str(target)],
            stages=[app.review.action, "portfolio_longitudinal", "risk_projection", "cutover_index"],
        )
    result = run_review(
        project, app, run_id=args.run_id, book_id=args.book,
        open_result=args.open_result or app.review.open_browser,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str)
          if isinstance(result, dict) else result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
