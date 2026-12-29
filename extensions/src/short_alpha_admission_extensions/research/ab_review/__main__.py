"""Generate an isolated, replayable A/B report from a sealed review and its releases."""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import time
import json
from pathlib import Path
import tempfile

import pandas as pd
from short_alpha_admission.infrastructure.files import (
    atomic_write_csv,
    atomic_write_json,
)

from ..paper_review.evidence import read_book
from ..paper_review.integrity import verify
from ..paper_review.replay import Case, replay
from ..paper_review.reports import reproduction, batches, summarize_events
from .gates import digest, gated, omit, reconcile_path
from .portfolio import exposures, paired, pressure, path_metrics
from .experiments import REPAIR, repair_prescreen, stress
from .experiments import registry, run_studies, frozen_atk


def publish(out, tables, meta):
    if out.exists():
        raise FileExistsError(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        folder = Path(tmp) / "complete"
        folder.mkdir()
        sizes = {}
        for name, rows in tables.items():
            df = pd.DataFrame(rows)
            sizes[name] = len(df)
            if len(df):
                atomic_write_csv(df, folder / (name + ".csv"), encoding="utf-8-sig")
        meta = dict(
            meta,
            rows=sizes,
            results={p.name: digest(p) for p in sorted(folder.glob("*.csv"))},
        )
        atomic_write_json(folder / "summary.json", meta)
        if out.exists():
            raise FileExistsError(out)
        folder.rename(out)


def inputs(args):
    review = args.review
    manifest = verify(review)
    if not {"receipts.jsonl", "market.json", "schedule.csv"} <= set(manifest):
        raise ValueError("need sealed receipts, market and schedule")
    releases = json.loads((review / "release_sha256.json").read_text())
    if not releases or any(
        Path(n).name != n or digest(args.archives / n) != value
        for n, value in releases.items()
    ):
        raise ValueError("release mismatch")
    receipts = [
        json.loads(r)
        for r in (review / "receipts.jsonl").read_text().splitlines()
        if r.strip()
    ]
    files = [
        args.market / n
        for n in ("bars.parquet", "calendar.csv", "benchmark.csv", "market.json")
    ]
    if digest(files[-1]) != manifest["market.json"]:
        raise ValueError("wrong market version")
    bars = pd.read_parquet(files[0]).rename(
        columns={"is_st_pit": "is_st_static", "volume_shares": "volume"}
    )
    bars["trade_date"] = pd.to_datetime(bars.trade_date)
    cal = pd.read_csv(files[1], parse_dates=["trade_date"])
    days = pd.DatetimeIndex(cal.loc[cal.is_open.eq(1), "trade_date"])
    if (
        not days.is_unique
        or not days.is_monotonic_increasing
        or not bars.columns.is_unique
    ):
        raise ValueError("calendar or price schema")
    benchmark = (
        pd.read_csv(files[2], parse_dates=["trade_date"])
        .set_index("trade_date", verify_integrity=True)
        .benchmark_return
    )
    current = pd.read_csv(args.cohort / "current.csv")
    summary = args.cohort / "summary.json"
    provenance = json.loads(summary.read_text())
    expected = provenance["inputs"]
    if any(
        expected.get(n) != manifest[n]
        for n in ("receipts.jsonl", "release_sha256.json")
    ):
        raise ValueError("cohort was built from different inputs")
    if any(p.name in expected and digest(p) != expected[p.name] for p in files):
        raise ValueError("cohort market inputs have changed")
    files.append(summary)
    books = pd.read_csv(args.cohort / "books.csv")
    if (
        set(books.release_sha256) != set(releases.values())
        or not books.book.is_unique
        or current.duplicated(["book", "strategy_id"]).any()
        or set(books.book) != set(current.book)
    ):
        raise ValueError("roster snapshot does not match releases")
    files.extend(
        [
            review / "SHA256SUMS",
            args.cohort / "current.csv",
            args.cohort / "books.csv",
            args.pairs,
        ]
    )
    if args.styles:
        files.append(args.styles)
    files.extend(args.source_check)
    return releases, receipts, bars, days, benchmark, current, books, files


def run(args):
    if args.delay < 0 or args.max_age_days < 0:
        raise ValueError("negative review parameter")
    for root in (args.review, args.archives, args.cohort, args.market, args.studies):
        if root and args.output.resolve().is_relative_to(root.resolve()):
            raise ValueError("output inside an input directory")
    if args.output.exists():
        raise FileExistsError(args.output)
    releases, receipts, bars, days, benchmark, current, books, files = inputs(args)
    tables = defaultdict(list)
    if len({p.name for p in files}) != len(files):
        raise ValueError("ambiguous filenames")
    hashes = {p.name: digest(p) for p in files}
    for report in args.source_check:
        record = json.loads(report.read_text())
        ok = (
            record["status"] == "MATCH"
            and not record.get("provider_rejection")
            and record.get("fallback_to_local_tushare") is False
            and record.get("fallback_datasets") == []
            and record.get("matched_keys", 0) > 0
            and record.get("mismatched_keys") == 0
            and record.get("only_local") == 0
            and record.get("only_qdata") == 0
        )
        tables["data_checks"].append(
            dict(
                file=report.name,
                snapshot=record.get("qdata_snapshot_id"),
                start=record.get("start"),
                end=record.get("end"),
                status="matched_keys_only" if ok else "blocked",
                mismatches=record.get("mismatched_keys"),
                reason=record.get("provider_rejection"),
            )
        )
    tables["inventory"] = current
    tables["empty_reasons"] = pd.read_csv(args.review / "schedule.csv")
    arms = registry(args.pairs)
    plans = {}
    for name, h in sorted(releases.items()):
        sessions = read_book(args.archives / name, receipts, artifact_only=True)
        last = sessions[-1]
        book = last.book
        roster = current[current.book.eq(book)]
        budget = {
            a["strategy_id"]: a["allocation"]
            for a in last.meta["resolved_config"]["allocations"]
            if a["allocation"] > 0
        }
        if (
            book in plans
            or roster.empty
            or not books.loc[books.release_sha256.eq(h), "book"].eq(book).all()
            or not roster.signal_date.eq(last.meta["trade_date"]).all()
            or len(sessions)
            != int(books.loc[books.release_sha256.eq(h), "sessions"].item())
            or not roster.plan_sha256.eq(last.digest).all()
            or roster.set_index("strategy_id").allocation.to_dict() != budget
        ):
            raise ValueError("cohort identity or budget mismatch")
        plans[book] = sessions
        if not last.netted:
            tables["decisions"].append(
                dict(book=book, reason="legacy_weight_model", decision="observe")
            )
            continue
        original = replay(sessions, bars, days, Case("original"))
        checks = reproduction(sessions, original)
        if not checks or not all(r["passed"] for r in checks):
            raise ValueError(f"failed original reproduction: {book}")
        tables["reproduction"].extend(checks)
        accepted, clock = gated(sessions, args.delay, args.cutoff)
        tables["clock"].extend(clock)
        evidence = {s.day: row for s, row in zip(sessions, clock)}
        for event in summarize_events(sessions, benchmark):
            proof = evidence[event["signal_date"]]
            event["archived_phase"] = event["verified_phase"]
            if not proof["kept"]:
                event["verified_phase"] = "not_timely"
            tables["events"].append(event)
        base = replay(accepted, bars, days, Case("intent"))
        for key in ("paths", "positions", "trades", "intents"):
            tables[key].extend(base[key])
        balance = reconcile_path(base, base["paths"][0]["opening_equity_cny"])
        tables["settlement"].extend(balance)
        blocked = not all(r["balanced"] for r in balance)
        tables["decisions"].append(
            dict(
                book=book,
                decision="repair" if blocked else "observe",
                reason="unexplained_cash"
                if blocked
                else (
                    "no_timed_fill"
                    if not sum(d["buy_notional_cny"] for d in base["paths"])
                    else "archived_intents_only"
                ),
                sessions=len(sessions),
                orders=sum(x["kept"] for x in clock[:-1]),
                pending=clock[-1]["intent_count"],
                forward_eligible=False,
            )
        )
        if blocked:
            continue
        if any(x["kept"] for x in clock[:-1]):
            for scenario, trial in stress(accepted, bars, days):
                bal = reconcile_path(trial, trial["paths"][0]["opening_equity_cny"])
                if not all(r["balanced"] for r in bal):
                    raise ValueError("unbalanced stress trial")
                tables["stress"].append(
                    dict(book=book, scenario=scenario, **path_metrics(trial["paths"]))
                )
        if REPAIR in budget:
            for scenario, source in [("recorded_clock", sessions), ("timed", accepted)]:
                screened, skipped = repair_prescreen(source, bars, days)
                original_orders = (
                    replay(source, bars, days, Case("intent"))
                    if scenario == "recorded_clock"
                    else base
                )
                tables["repair_omissions"].extend(
                    dict(scenario=scenario, **x) for x in skipped
                )
                tables["repair_frozen"].append(
                    dict(
                        book=book,
                        scenario=scenario,
                        omitted=len(skipped),
                        **paired(screened["paths"], original_orders["paths"]),
                    )
                )
        if book == "live_attack_v0201":
            for scenario, source in [("recorded_clock", sessions), ("timed", accepted)]:
                variants = dict(frozen_atk(source, bars, days, arms))
                for arm, trial in variants.items():
                    ref = (
                        "replace_equal_brar"
                        if arm == "replace_equal_pv"
                        else "original"
                    )
                    tables["atk_frozen"].append(
                        dict(
                            book=book,
                            scenario=scenario,
                            status="diagnostic"
                            if any(d["buy_notional_cny"] for d in trial["paths"])
                            else "no_fill",
                            arm=arm,
                            reference=ref,
                            **paired(trial["paths"], variants[ref]["paths"]),
                        )
                    )
        removed = set(roster.loc[roster.roster_limit.notna(), "strategy_id"])
        experiments = [
            ("all", set(), "baseline"),
            ("restricted", removed, "baseline"),
            ("double_cost", set(), "double_cost"),
        ]
        experiments.extend((sid, {sid}, "baseline") for sid in sorted(budget))
        active = {
            sid
            for s in accepted[:-1]
            if not s.orders.empty
            for sid in s.orders.strategy_id
        }
        for label, drop, change in experiments:
            changed = bool(drop & active) or change != "baseline"
            run = (
                replay(omit(accepted, drop), bars, days, Case("intent", change))
                if changed
                else base
            )
            for actual, control in zip(base["paths"], run["paths"], strict=True):
                tables["marginal_daily"].append(
                    dict(
                        book=book,
                        comparison=label,
                        trade_date=actual["trade_date"],
                        net=actual["net_return"],
                        control_net=control["net_return"],
                        delta=actual["net_return"] - control["net_return"],
                        capital=actual["opening_equity_cny"],
                    )
                )
            if changed and not all(
                x["balanced"]
                for x in reconcile_path(run, run["paths"][0]["opening_equity_cny"])
            ):
                raise ValueError(f"unexplained counterfactual cash: {book} {label}")
            tables["marginal"].append(
                dict(
                    book=book,
                    comparison=label,
                    has_timed_intent=bool(active & drop),
                    control_buy=sum(p["buy_notional_cny"] for p in run["paths"]),
                    control_net=path_metrics(run["paths"])["net"],
                    **paired(base["paths"], run["paths"]),
                )
            )
    tables["batches"] = batches(tables["events"])
    tables["pressure"] = pressure(tables["paths"], benchmark)
    styles = pd.read_csv(args.styles) if args.styles else None
    for source, key in [
        (tables["positions"], "timed"),
        (
            pd.read_csv(args.review / "positions.csv").query(
                "case=='original_baseline'"
            ),
            "recorded",
        ),
    ]:
        tables[key + "_risk"], tables[key + "_overlap"] = exposures(
            pd.DataFrame(source), styles, args.max_age_days
        )
    marginal = pd.DataFrame(tables["marginal"])
    if not marginal.empty:
        merged = current.merge(
            marginal,
            left_on=["book", "strategy_id"],
            right_on=["book", "comparison"],
            how="left",
            validate="1:1",
        )
        for sid, g in merged.groupby("strategy_id"):
            observed = g[g.has_timed_intent.eq(True)]
            tables["strategy_index"].append(
                dict(
                    strategy_id=sid,
                    books=len(g),
                    timed_books=len(observed),
                    restricted_books=g.roster_limit.notna().sum(),
                    min_delta=observed.delta_net.min(),
                    max_delta=observed.delta_net.max(),
                    decision="observe",
                    reason="needs_complete_exit_and_full_pool"
                    if len(observed)
                    else "no_timed_intent",
                )
            )
    run_studies(
        arms,
        args.studies,
        plans,
        bars,
        days,
        tables,
        hashes,
        delay=args.delay,
        cutoff=args.cutoff,
    )
    if args.studies:
        files.extend(
            args.studies / name for name in hashes.keys() - {p.name for p in files}
        )
    if any(digest(p) != hashes[p.name] for p in files) or any(
        digest(args.archives / n) != v for n, v in releases.items()
    ):
        raise ValueError("inputs changed during review")
    verify(args.review)
    publish(
        args.output,
        tables,
        dict(
            scope="diagnostic_only",
            authorization=False,
            delay_seconds=args.delay,
            internal_cutoff=str(args.cutoff),
            style_max_age_days=args.max_age_days,
            inputs=hashes,
            market=json.loads((args.review / "market.json").read_text())["limits"],
            code={
                p.name: digest(p) for p in sorted(Path(__file__).parent.glob("*.py"))
            },
        ),
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("review", "archives", "market", "cohort", "output"):
        p.add_argument("--" + name, required=True, type=Path)
    p.add_argument(
        "--pairs", type=Path, default=Path("docs/operations/INTEGRITY_PAIRS.csv")
    )
    p.add_argument("--styles", type=Path)
    p.add_argument("--studies", type=Path)
    p.add_argument("--source-check", type=Path, action="append", default=[])
    p.add_argument("--max-age-days", type=int, default=0)
    p.add_argument("--delay", type=int, default=0)
    p.add_argument("--cutoff", type=time.fromisoformat, default=time(9, 30))
    run(p.parse_args())


if __name__ == "__main__":
    main()
