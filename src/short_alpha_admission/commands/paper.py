from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from short_alpha_admission.infrastructure.paths import paper_root, resolve_project_path
from short_alpha_admission.artifacts.store import validate_run_id
from short_alpha_admission.execution.simulator import ExecutionConfig
from short_alpha_admission.paper import paper_preflight, run_paper_daily, run_paper_session
from short_alpha_admission.paper.book import init_book
from short_alpha_admission.paper.report import generate_paper_book_report, generate_paper_session_report
from short_alpha_admission.plugins.commands import run_command
from short_alpha_admission.plugins.resources import extension_resource


DEFAULT_HISTORY_START = "2021-01-01"


def _resolve_history_start(book: Path, requested: str | None) -> str:
    """Use an explicit override, otherwise inherit the frozen book contract."""
    if requested:
        return str(requested)[:10]
    config_path = book / "book_config.json"
    if not config_path.exists():
        return DEFAULT_HISTORY_START
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"cannot read paper book config: {config_path}: {exc}") from exc
    history_start = str(payload.get("history_start") or "").strip()[:10]
    if not history_start:
        raise RuntimeError(f"paper book does not freeze history_start: {config_path}")
    return history_start


def _session_exit_code(session: Path) -> int:
    """Return non-zero when a formal ACTIVE sleeve made the session incomplete."""
    manifest_path = session / "manifest.json"
    try:
        status = json.loads(manifest_path.read_text(encoding="utf-8")).get("status")
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"cannot read paper session manifest: {manifest_path}: {exc}") from exc
    return 3 if status in {"PARTIAL", "FAILED"} else 0


def main(argv: list[str] | None = None) -> int:
    project = Path(os.environ.get("SAA_PROJECT_ROOT", Path.cwd())).expanduser().resolve()
    parser = argparse.ArgumentParser(description="Replay registered strategies in paper-only mode")
    parser.add_argument("--strategies", help="comma-separated explicit override; default uses ACTIVE and SHADOW roster entries")
    parser.add_argument("--weights")
    parser.add_argument("--start", default="2021-01-01")
    parser.add_argument("--end", default="2026-06-30")
    parser.add_argument("--cost", type=float, default=0.0015)
    parser.add_argument("--paper-slippage-bps", type=float, default=5.0)
    parser.add_argument("--capital-base-cny", type=float, default=10_000_000.0)
    parser.add_argument("--min-amount-cny", type=float, default=20_000_000.0)
    parser.add_argument("--max-open-gap", type=float, default=0.07)
    parser.add_argument("--participation-rate", type=float, default=0.02)
    parser.add_argument("--run-id", default="paper_latest")
    parser.add_argument("--trade-date", help="run one idempotent incremental paper session")
    parser.add_argument("--check-only", action="store_true", help="validate current-day source freshness without writing a paper session")
    parser.add_argument(
        "--history-start",
        help="fixed replay start; existing books inherit book_config.json when omitted",
    )
    parser.add_argument("--output-root", default=str(paper_root(project)))
    parser.add_argument("--profile", default=str(extension_resource("profiles", "forward_paper_daily_v9.yaml")))
    parser.add_argument("--book-kind", choices=["REHEARSAL", "FORWARD"], default="REHEARSAL")
    parser.add_argument("--paper-init", action="store_true", help="freeze a book before its first forward signal")
    parser.add_argument("--first-eligible-trade-date")
    parser.add_argument("--supersedes-book", help="predecessor book to close explicitly during paper-init")
    parser.add_argument("--regime-check-dir", help="immutable T-day regime observation to attach to a daily paper session")
    parser.add_argument("--activation-policy", default=str(extension_resource("config", "regime", "activation_policy.forward_holdout_v1.yaml")))
    parser.add_argument("--refresh-release", action="store_true", help="refresh core data and publish a release")
    parser.add_argument("--gen-html", default=True, action=argparse.BooleanOptionalAction, help="generate HTML report after paper session")
    parser.add_argument("--strategies-from-config", action="store_true", help="use all ACTIVE and SHADOW strategies from the configured roster")
    parser.add_argument("--inventory-from-config", action="store_true", help="freeze the complete configured inventory, including non-runnable rows")
    args = parser.parse_args(argv)
    args.run_id = validate_run_id(args.run_id)
    ExecutionConfig(
        one_way_cost=args.cost,
        capital_base_cny=args.capital_base_cny,
        min_amount_cny=args.min_amount_cny,
        max_open_gap=args.max_open_gap,
        participation_rate=args.participation_rate,
        entry_model="next_vwap",
        slippage_mode="fixed",
        fixed_slippage_bps=args.paper_slippage_bps,
    )
    args.output_root = resolve_project_path(project, args.output_root)
    args.profile = resolve_project_path(project, args.profile)
    args.activation_policy = resolve_project_path(project, args.activation_policy)
    if args.regime_check_dir:
        args.regime_check_dir = resolve_project_path(project, args.regime_check_dir)
    if args.supersedes_book:
        args.supersedes_book = resolve_project_path(project, args.supersedes_book)

    if args.refresh_release:
        if not args.trade_date:
            parser.error("--refresh-release requires --trade-date")
        return_code = run_command(
            "data-refresh",
            [
                "backfill", "--trade-date", args.trade_date, "--with-extended",
                "--profile", str(args.profile), "--resume",
            ],
        )
        if return_code:
            return return_code

    ids = [item.strip() for item in args.strategies.split(",") if item.strip()] if args.strategies else []

    if args.strategies_from_config or args.inventory_from_config:
        from short_alpha_admission.config import load_config
        from short_alpha_admission.config.card_loader import load_card
        from short_alpha_admission.plugins.registry import build_registry
        config = load_config(Path(args.profile), project_root=project)
        registry = build_registry(project)
        config_ids = [a.strategy_id for a in config.allocations if a.enabled and (args.inventory_from_config or a.is_runnable)]
        from_config = [sid for sid in config_ids if sid in registry]
        skipped = [sid for sid in config_ids if sid not in registry]
        if skipped:
            print(f"[paper] Skipping strategies not in registry: {', '.join(skipped)}")
        card_filtered = []
        for sid in from_config:
            spec = registry[sid]
            card = load_card(spec.card_path)
            if (not args.inventory_from_config and card.max_portfolio_weight is not None
                    and card.max_portfolio_weight <= 1e-9):
                print(f"[paper] Skipping {sid}: max_portfolio_weight={card.max_portfolio_weight}")
                continue
            card_filtered.append(sid)
        ids = card_filtered
        print(f"[paper] Using {len(ids)} strategies from config: {', '.join(ids)}")

    if not ids:
        from short_alpha_admission.config import load_config
        config = load_config(Path(args.profile), project_root=project)
        ids = [item.strategy_id for item in config.allocations if item.is_runnable]
        print(f"[paper] Using default roster ({len(ids)} strategies): {', '.join(ids)}")

    if not ids:
        parser.error("no strategies to run")

    output_root = args.output_root
    if args.paper_init:
        history_start = args.history_start or DEFAULT_HISTORY_START
        execution_contract = {
            "one_way_cost": args.cost,
            "paper_slippage_bps": args.paper_slippage_bps,
            "capital_base_cny": args.capital_base_cny,
            "min_amount_cny": args.min_amount_cny,
            "max_open_gap": args.max_open_gap,
            "participation_rate": args.participation_rate,
        }
        init_book(
            output_root / args.run_id, project_root=project, profile_path=Path(args.profile),
            strategy_ids=ids, book_kind=args.book_kind,
            first_eligible_trade_date=args.first_eligible_trade_date,
            history_start=history_start,
            execution_contract=execution_contract,
            activation_policy_path=Path(args.activation_policy),
            supersedes_book=Path(args.supersedes_book) if args.supersedes_book else None,
        )
        print(output_root / args.run_id / "book_config.json")
        return 0

    if args.check_only:
        if not args.trade_date:
            parser.error("--check-only requires --trade-date")
        health = paper_preflight(
            project, project, ids, args.trade_date, args.weights, Path(args.profile),
            require_release=args.book_kind == "FORWARD",
        )
        health.to_csv(sys.stdout, index=False)
        return 2 if health.status.eq("BLOCK").any() else 0
    if args.trade_date:
        history_start = _resolve_history_start(output_root / args.run_id, args.history_start)
        session = run_paper_daily(
            root=project, project_root=project, strategy_ids=ids, trade_date=args.trade_date,
            history_start=history_start, output_root=output_root, run_id=args.run_id,
            weights_text=args.weights, cost=args.cost, paper_slippage_bps=args.paper_slippage_bps,
            capital_base_cny=args.capital_base_cny, min_amount_cny=args.min_amount_cny,
            max_open_gap=args.max_open_gap, participation_rate=args.participation_rate,
            profile_path=Path(args.profile), book_kind=args.book_kind,
            regime_check_dir=Path(args.regime_check_dir) if args.regime_check_dir else None,
            activation_policy_path=Path(args.activation_policy),
        )
        if args.gen_html:
            out_dir = output_root / args.run_id
            sessions_dir = out_dir / "sessions"
            if sessions_dir.exists():
                session_dirs = sorted(sessions_dir.glob("trade_date=*"))
                if session_dirs:
                    html_path = generate_paper_session_report(session_dirs[-1], run_id=args.run_id)
                    print(f"[paper] Session HTML report: {html_path}")
            book_html = generate_paper_book_report(out_dir, run_id=args.run_id)
            print(f"[paper] Book HTML report: {book_html}")
        return _session_exit_code(session)
    else:
        out = run_paper_session(
            root=project, project_root=project, strategy_ids=ids,
            start=args.start, end=args.end, output_root=output_root, run_id=args.run_id,
            weights_text=args.weights, cost=args.cost, paper_slippage_bps=args.paper_slippage_bps,
            capital_base_cny=args.capital_base_cny, min_amount_cny=args.min_amount_cny,
            max_open_gap=args.max_open_gap, participation_rate=args.participation_rate,
            profile_path=Path(args.profile),
        )
        if args.gen_html:
            html_path = generate_paper_book_report(out, run_id=args.run_id)
            print(f"[paper] HTML report generated: {html_path}")
            print(f"[paper] Open in browser: file://{html_path.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
