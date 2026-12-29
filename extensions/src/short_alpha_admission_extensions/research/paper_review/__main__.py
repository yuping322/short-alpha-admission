"""Run once on explicitly supplied local snapshots. No scheduler or broker integration."""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path

import pandas as pd
from short_alpha_admission.infrastructure.files import (
    atomic_write_csv,
    atomic_write_json,
    atomic_write_text,
)

from ...strategies.review_calendar import ReviewCalendar
from .evidence import TZ, read_book, TREND, REPAIR
from .reports import (
    inspect_book,
    summarize_events,
    metrics,
    batches,
    reproduction,
    repair_stats,
)
from .replay import Case, replay, CHANGES, arrivals, pending_repair


def table(path):
    df = pd.read_parquet(path) if path.suffix == ".parquet" else pd.read_csv(path)
    df["trade_date"] = pd.to_datetime(df.trade_date, errors="raise")
    return df


def run(args, *, original_only=False):
    out = defaultdict(list)
    receipts = []
    for receipt in args.receipts:
        receipts.extend(
            json.loads(line)
            for line in receipt.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
    calendar = benchmark = bars = schedule = None
    if args.calendar:
        days = table(args.calendar)
        if "is_open" in days:
            days = days[days.is_open.eq(1)]
        calendar = pd.DatetimeIndex(days.trade_date)
        schedule = ReviewCalendar(calendar, pd.Timestamp(args.anchor))
    if args.benchmark:
        benchmark = (
            table(args.benchmark)
            .set_index("trade_date", verify_integrity=True)
            .benchmark_return
        )
    if args.prices:
        bars = table(args.prices).rename(
            columns={"volume_shares": "volume", "is_st_pit": "is_st_static"}
        )
        if not bars.columns.is_unique:
            raise ValueError("ambiguous price columns")
    seen = set()
    symbols = set()
    for path in args.book:
        if path.is_dir() and args.output.resolve().is_relative_to(path.resolve()):
            raise ValueError("output inside paper book")
        sessions = read_book(path, receipts, artifact_only=args.artifact_only)
        book = sessions[0].book
        if book in seen:
            raise ValueError("duplicate book")
        seen.add(book)
        if sessions[0].netted:
            for session in sessions:
                for frame in (session.orders, session.net, session.holdings):
                    if not frame.empty:
                        symbols.update(frame.stock_code)
        if args.witness:
            now = pd.Timestamp.now(tz=TZ)
            for s in sessions:
                if s.created > now:
                    raise ValueError("future manifest")
                out["receipts"].append(
                    dict(
                        **s.identity(), visible_at=now.isoformat(), source="local_read"
                    )
                )
        groups = inspect_book(sessions, schedule)
        for name, records in groups.items():
            out[name].extend(records)
        out["events"].extend(summarize_events(sessions, benchmark))
        if not sessions[0].netted or bars is None:
            continue
        ids = set().union(
            *(set(s.orders.strategy_id) for s in sessions if not s.orders.empty)
        )
        if not original_only:
            out["pending_repair"].extend(pending_repair(sessions, bars))
        cases = [Case("original")]
        clocks = () if original_only else ("intent", "created", "verified", "skip")
        for clock in clocks:
            if clock in {"verified", "skip"} and not arrivals(
                sessions, Case("verified")
            ):
                out["unavailable"].append(
                    dict(
                        book=book,
                        case=clock,
                        reason="no verified plan eligible before expiry",
                    )
                )
                continue
            cases.append(Case(clock))
            if clock != "skip":
                for change in CHANGES:
                    if (
                        REPAIR if change in ("liquidity", "locked", "loss") else TREND
                    ) in ids:
                        cases.append(Case(clock, change))
        for case in cases:
            result = replay(sessions, bars, calendar, case)
            if case.clock == "original":
                checks = reproduction(sessions, result)
                out["reproduction"].extend(checks)
                if args.require_match and not all(day["passed"] for day in checks):
                    raise ValueError(
                        f"{book} frozen orders do not reproduce recorded account"
                    )
            for name, records in result.items():
                out[name].extend(records)
    out["symbols"] = [dict(stock_code=code) for code in sorted(symbols)]
    out["batches"] = batches(out["events"])
    out["repair_stats"] = repair_stats(out["repair_events"])
    out["comparison"] = metrics(out["paths"], benchmark)
    records = pd.DataFrame(out["execution"])
    buys = (
        records[(records.action == "BUY") & (records.shares > 0)]
        if not records.empty
        else records
    )
    summary = dict(
        artifact_only=args.artifact_only,
        buy_timing_gate=buys.timing_gate.value_counts().to_dict()
        if not buys.empty
        else {},
        books=len(seen),
        sessions=len(out["evidence"]),
        net_filled_buys=len(buys),
        net_rejected=sum(
            row["execution_status"] == "REJECTED" for row in out["execution"]
        ),
        timing={
            k: buys[k].value_counts().to_dict()
            for k in ("created_phase", "verified_phase")
            if not buys.empty
        },
        replay_requested=bars is not None,
        matched_days=sum(int(row["passed"]) for row in out["reproduction"]),
        checked_days=len(out["reproduction"]),
        completed_verified_trend_batches=sum(
            int(b["verified_nonoverlap"])
            for b in out["batches"]
            if b["strategy_id"] == TREND
        ),
    )
    args.output.mkdir(parents=True, exist_ok=False)
    for name, rows in out.items():
        if not rows:
            continue
        if name == "receipts":
            atomic_write_text(
                args.output / "receipts.jsonl",
                "".join(json.dumps(row, allow_nan=False) + "\n" for row in rows),
            )
        else:
            atomic_write_csv(
                pd.DataFrame(rows), args.output / (name + ".csv"), encoding="utf-8-sig"
            )
    atomic_write_json(args.output / "summary.json", summary)
    return summary


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--book", type=Path, nargs="+", required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--receipts", type=Path, nargs="*", default=[])
    p.add_argument(
        "--witness",
        action="store_true",
        help="write a new local observation receipt, never backdated",
    )
    p.add_argument(
        "--artifact-only",
        action="store_true",
        help="use only GitHub collector receipts for replay",
    )
    p.add_argument("--calendar", type=Path)
    p.add_argument("--anchor")
    p.add_argument("--prices", type=Path)
    p.add_argument("--require-match", action="store_true")
    p.add_argument("--benchmark", type=Path)
    args = p.parse_args(argv)
    if args.require_match and not args.prices:
        p.error("--require-match requires --prices")
    if bool(args.anchor) != bool(args.calendar) or (args.prices and not args.calendar):
        p.error("supply --anchor with --calendar, both required for price replay")
    print(json.dumps(run(args), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
