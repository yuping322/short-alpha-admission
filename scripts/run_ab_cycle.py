"""Read-only paper ledger audit. Generate an isolated docs candidate, never push it."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, time
import json
import os
from pathlib import Path
import re
import subprocess
from types import SimpleNamespace

import pandas as pd

from scripts import review_paper_cohort as cohort
from scripts.check_paper_ledgers import ledger_inventory
from short_alpha_admission.infrastructure.files import (
    atomic_write_json,
    atomic_write_text,
)
from short_alpha_admission_extensions.research.ab_review import __main__ as review
from short_alpha_admission_extensions.research.ab_review.gates import (
    digest,
    fingerprint,
    gated,
)
from short_alpha_admission_extensions.research.paper_review import __main__ as paper
from short_alpha_admission_extensions.research.paper_review.reports import inspect_book

ROOT = Path(__file__).resolve().parents[1]
DELAY = 60
ANCHOR = "2026-12-07"
PILOTS = ["live_pure_equity_v0140", "live_pure_equity_v0142"]


def inspect(snapshot, work, day):
    archives = snapshot / "archives"
    proof = snapshot / "proof" / "receipts.jsonl"
    hashes = snapshot / "release_sha256.json"
    manifest = json.loads(hashes.read_text(encoding="utf-8"))
    expected = {asset: book for _, book, _, asset in ledger_inventory()}
    if not expected or set(expected) != set(manifest):
        raise ValueError("incomplete inventory")
    bindings = {p: digest(p) for p in (proof, hashes)}
    receipts = [
        json.loads(line)
        for line in proof.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    inputs = SimpleNamespace(
        archives=archives,
        hashes=hashes,
        receipts=proof,
        as_of=day,
        pilot=[],
        market=None,
        latency_seconds=DELAY,
        output=work / "roster",
    )
    cohort.run(inputs)
    current = pd.read_csv(inputs.output / "current.csv")
    books, symbols, clocks = {}, set(), Counter()
    first = day
    for name, book in sorted(expected.items()):
        path = archives / name
        bindings[path] = manifest[name]
        sessions = paper.read_book(path, receipts, artifact_only=True)
        last = sessions[-1]
        if last.book != book or last.day.date() != day:
            raise ValueError("wrong book or session")
        data = inspect_book(sessions)
        first = min(first, sessions[0].day.date())
        rows = current[current.book == book]
        errors = sum(
            r["diagnosis"] in {"input_or_builder_error", "missing_data"}
            and r["recorded_state"] == "ACTIVE"
            and r["trade_date"] == last.day
            for r in data["schedule"]
        )
        record = dict(
            sessions=len(sessions),
            restricted=int(rows.roster_limit.notna().sum()),
            errors=int(errors),
            netted=last.netted,
            revision=last.meta["code_revision"],
            policy=fingerprint(
                sorted(
                    (
                        r.strategy_id,
                        str(r.version),
                        float(r.allocation),
                        str(r.card_sha256),
                        r.entry_model,
                        r.risk_contract,
                        r.execution_contract,
                    )
                    for r in rows.itertuples()
                )
            ),
        )
        if last.netted:
            _, checks = gated(sessions, DELAY)
            clocks.update(x["clock_result"] for x in checks)
            fills = [x for x in data["execution"] if x["trade_date"] == last.day]
            record.update(
                clock=checks[-1]["clock_result"],
                pending=checks[-1]["intent_count"],
                buys=sum(x["action"] == "BUY" and x["shares"] > 0 for x in fills),
                sells=sum(x["action"] == "SELL" and x["shares"] > 0 for x in fills),
                rejected=sum(x["execution_status"] == "REJECTED" for x in fills),
            )
            for s in sessions:
                for frame in (s.orders, s.net, s.holdings):
                    if not frame.empty:
                        symbols.update(frame.stock_code)
        books[book] = record
    check_bindings(bindings)
    return (
        dict(
            books=books,
            plans=dict(clocks),
            seats=len(current),
            strategies=current.strategy_id.nunique(),
            trace=int(current.pre_sizing_count.notna().sum()),
            receipt_hash=bindings[proof],
            ledger_hash=fingerprint(manifest),
        ),
        sorted(symbols),
        first,
        inputs,
        bindings,
    )


def check_bindings(bindings):
    if any(digest(p) != value for p, value in bindings.items()):
        raise ValueError("changed frozen input")


def replay(inputs, work, market, bindings):
    """Seal only original paths. Counterfactuals run once in ab_review."""
    original = work / "original"
    files = {
        market / f: digest(market / f)
        for f in ("bars.parquet", "calendar.csv", "benchmark.csv", "market.json")
    }
    paper.run(
        SimpleNamespace(
            output=original,
            book=sorted(p for p in bindings if p.parent == inputs.archives),
            calendar=market / "calendar.csv",
            benchmark=market / "benchmark.csv",
            prices=market / "bars.parquet",
            receipts=[inputs.receipts],
            witness=False,
            artifact_only=True,
            anchor=ANCHOR,
            require_match=True,
        ),
        original_only=True,
    )
    check_bindings(bindings)
    for path in (inputs.receipts, inputs.hashes, market / "market.json"):
        atomic_write_text(original / path.name, path.read_text(encoding="utf-8"))
    atomic_write_text(
        original / "SHA256SUMS",
        "".join(f"{digest(f)}  {f.name}\n" for f in sorted(original.iterdir())),
    )
    inputs.pilot, inputs.market, inputs.output = PILOTS, market, work / "pilots"
    cohort.run(inputs)
    out = work / "paired"
    review.run(
        SimpleNamespace(
            archives=inputs.archives,
            review=original,
            market=market,
            cohort=inputs.output,
            pairs=ROOT / "docs/operations/INTEGRITY_PAIRS.csv",
            studies=None,
            styles=None,
            max_age_days=0,
            delay=DELAY,
            cutoff=time(9, 30),
            source_check=[],
            output=out,
        )
    )
    check_bindings({**bindings, **files})
    return out


def _site(exc):
    import traceback

    frames = traceback.extract_tb(exc.__traceback__)
    return " → ".join(
        f"{Path(f.filename).name}/{f.name}@{f.lineno}"
        for f in frames
        if Path(f.filename).is_relative_to(ROOT)
    )[-360:]


def cycle(
    work, *, weekly, history, snapshot=None, market=None, day=None, previous=None
):
    from short_alpha_admission_extensions.research.ab_review import brief

    if snapshot is not None and (day is None or (weekly and market is None)):
        raise ValueError("offline runs require --as-of and weekly --market")
    if snapshot is None and (day or market):
        raise ValueError("cannot mix live and offline inputs")
    for src in (snapshot, market, previous, history):
        if src and work.resolve().is_relative_to(src.resolve()):
            raise ValueError("use a fresh isolated work directory")
    work.mkdir(parents=True, exist_ok=False)
    stage = "collection"
    try:
        issues = []
        if snapshot is None:
            from short_alpha_admission_extensions.research.ab_review.collect import (
                collect,
                restore_proof,
            )

            snapshot = work / "input"
            if previous is None and os.environ.get("GITHUB_ACTIONS"):
                previous = restore_proof(work / "previous")
            status = collect(snapshot, previous)
            day = date.fromisoformat(status["as_of"])
            issues = status["issues"]
            for warning in issues:
                print(f"::warning::{warning}")
            if not status["complete"]:
                raise ValueError("incomplete release set")
        stage = "ledger"
        result, symbols, start, inputs, bindings = inspect(snapshot, work, day)
        result["collection_issues"] = len(issues)
        revision = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, timeout=20
        ).strip()
        run_id = os.environ.get("GITHUB_RUN_ID", "")
        base = dict(
            as_of=str(day),
            revision=revision,
            method=brief.METHOD,
            run=run_id if re.fullmatch("[0-9]+", run_id) else "",
        )
        daily = brief.daily(base, result)
        if daily["metrics"]["blocked"]:
            print(
                f"::warning::有 {daily['metrics']['blocked']} 个账户的最新计划未通过时点或凭证检查"
            )
        reports = {"daily": daily}
        if weekly:
            stage = "market"
            try:
                if market is None:
                    from short_alpha_admission_extensions.research.ab_review.auto_market import (
                        prepare_market,
                    )

                    market = work / "market"
                    prepare_market(symbols, start, day, market)
                stage = "replay"
                out = replay(inputs, work, market, bindings)
                stage = "comparison"
                reports["weekly"] = brief.weekly(
                    base, daily, out, inputs.output, history / "weekly"
                )
            except Exception as exc:
                # Neither provider response bodies nor individual trades belong in CI logs.
                print(f"::error::B {stage} ({type(exc).__name__}) {_site(exc)}")
                if not os.environ.get("GITHUB_ACTIONS"):
                    import traceback

                    traceback.print_exc()
                reports["weekly"] = dict(base, status="partial", blocked=stage)
        stage = "export"
        check_bindings(bindings)
        brief.export(reports, history, work / "docs")
        atomic_write_json(
            work / "outcome.json", {k: v["status"] for k, v in reports.items()}
        )
        for kind, report in reports.items():
            if report["status"] == "partial":
                print(f"::warning::{kind} 缺少完整证据，请查看报告。")
        return any(v["status"] == "partial" for v in reports.values())
    except Exception as exc:
        if not os.environ.get("GITHUB_ACTIONS"):
            raise
        print(
            f"::error::A/B {stage} ({type(exc).__name__}) {_site(exc)}，本次停止发布。"
        )
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--history", default=ROOT / "docs/ab", type=Path)
    parser.add_argument("--weekly", action="store_true")
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--market", type=Path)
    parser.add_argument("--as-of", dest="day", type=date.fromisoformat)
    parser.add_argument("--previous", type=Path)
    raise SystemExit(int(cycle(**vars(parser.parse_args()))))


if __name__ == "__main__":
    main()
