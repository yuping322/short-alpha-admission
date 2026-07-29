#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent
ROOT = PROJECT
SRC = PROJECT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from short_alpha_admission.paper import paper_preflight, run_paper_daily, run_paper_session
from short_alpha_admission.paper_book import init_book
from short_alpha_admission.paths import paper_root
from short_alpha_admission.paper_report import generate_paper_book_report, generate_paper_session_report


def main() -> int:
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
    parser.add_argument("--history-start", default="2021-01-01")
    parser.add_argument("--output-root", default=str(paper_root(PROJECT)))
    parser.add_argument("--profile", default=str(PROJECT / "config" / "strategy_profiles" / "forward_paper_daily_v7.yaml"))
    parser.add_argument("--book-kind", choices=["REHEARSAL", "FORWARD"], default="REHEARSAL")
    parser.add_argument("--paper-init", action="store_true", help="freeze a book before its first forward signal")
    parser.add_argument("--first-eligible-trade-date")
    parser.add_argument("--supersedes-book", help="predecessor book to close explicitly during paper-init")
    parser.add_argument("--regime-check-dir", help="immutable T-day regime observation to attach to a daily paper session")
    parser.add_argument("--activation-policy", default=str(PROJECT / "config" / "regime" / "activation_policy.forward_holdout_v1.yaml"))
    parser.add_argument("--refresh-release", action="store_true", help="refresh core data and publish a release")
    parser.add_argument("--gen-html", default=True, action=argparse.BooleanOptionalAction, help="generate HTML report after paper session")
    parser.add_argument("--strategies-from-config", action="store_true", help="use all ACTIVE and SHADOW strategies from paper_roster_v1.yaml")
    parser.add_argument("--inventory-from-config", action="store_true", help="freeze the complete configured inventory, including non-runnable rows")
    args = parser.parse_args()

    if args.refresh_release:
        if not args.trade_date:
            parser.error("--refresh-release requires --trade-date")
        result = subprocess.run(
            [sys.executable, str(PROJECT / "ops" / "daily_refresh.py"), "refresh",
             "--trade-date", args.trade_date, "--profile", args.profile],
            cwd=str(PROJECT), env=os.environ.copy(), capture_output=False,
        )
        if result.returncode:
            return result.returncode

    # -- Parse strategies --
    ids = [item.strip() for item in args.strategies.split(",") if item.strip()] if args.strategies else []

    if args.strategies_from_config or args.inventory_from_config:
        from short_alpha_admission.config import load_config
        from short_alpha_admission.registry import build_registry
        from short_alpha_admission.cards import load_card
        config = load_config(Path(args.profile))
        registry = build_registry(PROJECT)
        config_ids = [a.strategy_id for a in config.allocations if a.enabled and (args.inventory_from_config or a.is_runnable)]
        from_config = [sid for sid in config_ids if sid in registry]
        skipped = [sid for sid in config_ids if sid not in registry]
        if skipped:
            print(f"[run_paper] Skipping strategies not in registry: {', '.join(skipped)}")
        # Also skip strategies with max_portfolio_weight <= 0 in their card.
        # Inventory-only states are retained when --inventory-from-config is
        # used; the daily runner records them without building signals.
        card_filtered = []
        for sid in from_config:
            try:
                spec = registry[sid]
                card = load_card(spec.card_path)
                if (not args.inventory_from_config and card.max_portfolio_weight is not None
                        and card.max_portfolio_weight <= 1e-9):
                    print(f"[run_paper] Skipping {sid}: max_portfolio_weight={card.max_portfolio_weight}")
                    continue
                card_filtered.append(sid)
            except Exception as exc:
                print(f"[run_paper] WARNING: cannot check card for {sid}: {exc}, including anyway")
                card_filtered.append(sid)
        ids = card_filtered
        print(f"[run_paper] Using {len(ids)} strategies from config: {', '.join(ids)}")

    if not ids:
        from short_alpha_admission.config import load_config
        config = load_config(Path(args.profile))
        ids = [item.strategy_id for item in config.allocations if item.is_runnable]
        print(f"[run_paper] Using default roster ({len(ids)} strategies): {', '.join(ids)}")

    if not ids:
        parser.error("no strategies to run")

    output_root = Path(args.output_root)
    if args.paper_init:
        execution_contract = {
            "one_way_cost": args.cost,
            "paper_slippage_bps": args.paper_slippage_bps,
            "capital_base_cny": args.capital_base_cny,
            "min_amount_cny": args.min_amount_cny,
            "max_open_gap": args.max_open_gap,
            "participation_rate": args.participation_rate,
        }
        init_book(
            output_root / args.run_id, project_root=PROJECT, profile_path=Path(args.profile),
            strategy_ids=ids, book_kind=args.book_kind,
            first_eligible_trade_date=args.first_eligible_trade_date,
            history_start=args.history_start,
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
            ROOT, PROJECT, ids, args.trade_date, args.weights, Path(args.profile),
            require_release=args.book_kind == "FORWARD",
        )
        health.to_csv(sys.stdout, index=False)
        return 2 if health.status.eq("BLOCK").any() else 0
    if args.trade_date:
        run_paper_daily(
            root=ROOT, project_root=PROJECT, strategy_ids=ids, trade_date=args.trade_date,
            history_start=args.history_start, output_root=output_root, run_id=args.run_id,
            weights_text=args.weights, cost=args.cost, paper_slippage_bps=args.paper_slippage_bps,
            capital_base_cny=args.capital_base_cny, min_amount_cny=args.min_amount_cny,
            max_open_gap=args.max_open_gap, participation_rate=args.participation_rate,
            profile_path=Path(args.profile), book_kind=args.book_kind,
            regime_check_dir=Path(args.regime_check_dir) if args.regime_check_dir else None,
            activation_policy_path=Path(args.activation_policy),
        )
        # -- HTML report for daily mode --
        if args.gen_html:
            out_dir = Path(args.output_root) / args.run_id
            sessions_dir = out_dir / "sessions"
            if sessions_dir.exists():
                session_dirs = sorted(sessions_dir.glob("trade_date=*"))
                if session_dirs:
                    try:
                        html_path = generate_paper_session_report(session_dirs[-1], run_id=args.run_id)
                        print(f"[run_paper] Session HTML report: {html_path}")
                    except Exception as exc:
                        print(f"[run_paper] WARNING: session HTML report failed: {exc}")
            try:
                book_html = generate_paper_book_report(out_dir, run_id=args.run_id)
                print(f"[run_paper] Book HTML report: {book_html}")
            except Exception as exc:
                print(f"[run_paper] WARNING: book HTML report failed: {exc}")
    else:
        out = run_paper_session(
            root=ROOT, project_root=PROJECT, strategy_ids=ids,
            start=args.start, end=args.end, output_root=output_root, run_id=args.run_id,
            weights_text=args.weights, cost=args.cost, paper_slippage_bps=args.paper_slippage_bps,
            capital_base_cny=args.capital_base_cny, min_amount_cny=args.min_amount_cny,
            max_open_gap=args.max_open_gap, participation_rate=args.participation_rate,
            profile_path=Path(args.profile),
        )
        # -- HTML report --
        if args.gen_html:
            try:
                html_path = generate_paper_book_report(out, run_id=args.run_id)
                print(f"[run_paper] HTML report generated: {html_path}")
                print(f"[run_paper] Open in browser: file://{html_path.resolve()}")
            except Exception as exc:
                print(f"[run_paper] WARNING: HTML report failed: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
