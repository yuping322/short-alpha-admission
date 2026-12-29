"""Review immutable paper releases against the current roster. No network or ledger writes."""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import replace
from datetime import date
from functools import lru_cache
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile

from tempfile import TemporaryDirectory

import pandas as pd
from short_alpha_admission.infrastructure.files import (
    atomic_write_csv,
    atomic_write_json,
)
import yaml

from scripts.check_paper_ledgers import ledger_inventory, runtime_pins
from short_alpha_admission_extensions.config import _strategy_rows
from short_alpha_admission_extensions.research.paper_review.evidence import (
    PATTERN,
    read_book,
)
from short_alpha_admission_extensions.research.paper_review.replay import (
    Case,
    contract,
    replay,
)
from short_alpha_admission_extensions.research.paper_review.reports import reproduction

ROOT = Path(__file__).resolve().parents[1]
CARDS = "extensions/src/short_alpha_admission_extensions/resources/strategy_cards"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args], timeout=30)


def windows(evidence, cutoff):
    spans = [evidence.get(k + "_period") for k in ("research", "validation", "lockbox")]
    if not all(isinstance(x, list) and len(x) == 2 for x in spans):
        return "missing"
    try:
        periods = [
            (date.fromisoformat(str(a)), date.fromisoformat(str(b))) for a, b in spans
        ]
    except ValueError:
        return "invalid"
    if any(b < a for a, b in periods):
        return "invalid"
    if any(b > cutoff for _, b in periods):
        return "unfinished"
    if any(p[1] >= q[0] for p, q in zip(periods, periods[1:])):
        return "overlap"
    return "ordered_dates_only"


@lru_cache(maxsize=512)
def card_info(revision, sid, version, cutoff):
    if not revision:
        return {"window_status": "missing_revision"}
    if not re.fullmatch("[0-9a-f]{40}", revision) or not re.fullmatch(r"[\w.-]+", sid):
        raise ValueError("invalid frozen identity")
    raw = git("show", f"{revision}:{CARDS}/{sid}.yaml")
    card = yaml.safe_load(raw)
    if (card["strategy_id"], card["version"]) != (sid, version):
        raise ValueError(f"frozen card mismatch: {sid}@{revision}")
    evidence = card.get("evidence") or {}
    return dict(
        card_sha256=digest(raw),
        window_status=windows(evidence, cutoff),
        tried=evidence.get("tested_variants"),
        selected=evidence.get("selection_count"),
        census=evidence.get("trial_census_status"),
        family=evidence.get("experiment_family"),
        card_entry=(card.get("execution") or {}).get("entry_model"),
    )


def archived_counts(path, sessions):
    """Verify every declared file, including the observations outside read_book."""
    manifests = {s.meta["trade_date"]: s.meta["artifacts"] for s in sessions}
    remaining = {(d, name) for d, files in manifests.items() for name in files}
    counts, before = {}, {}
    with tarfile.open(path, encoding="utf-8") as archive:
        for item in archive:
            m = PATTERN.search(item.name)
            if not item.isfile() or not m:
                continue
            day, name = m.groups()
            if name == "manifest.json" or (
                name == "paper_report.html" and name not in manifests[day]
            ):
                continue
            if (day, name) not in remaining:
                raise ValueError(f"duplicate or undeclared file {day}/{name}")
            remaining.remove((day, name))
            blob = archive.extractfile(item).read()
            if digest(blob) != manifests[day][name]:
                raise ValueError(f"changed artifact {day}/{name}")
            if name == "pre_sizing_signals.parquet":
                frame = pd.read_parquet(io.BytesIO(blob))
                if not frame.empty:
                    if (
                        not pd.to_datetime(frame.signal_date)
                        .eq(pd.Timestamp(day))
                        .all()
                    ):
                        raise ValueError("off-date pre-sizing trace")
                    before[day] = (
                        frame.groupby(["strategy_id", "strategy_version"])
                        .size()
                        .to_dict()
                    )
                else:
                    before[day] = {}
            if name == "research_observations.parquet":
                frame = pd.read_parquet(io.BytesIO(blob))
                if not {"trade_date", "strategy_id", "n_names"} <= set(frame):
                    continue
                frame = frame[pd.to_datetime(frame.trade_date).eq(pd.Timestamp(day))]
                for sid, group in frame.groupby("strategy_id"):
                    if len(group) == 1:
                        counts[day, sid] = group.n_names.iloc[0]
    if remaining:
        raise ValueError(f"missing artifacts: {sorted(remaining)[:3]}")
    return counts, before


def roster_limit(row, roster):
    current = roster.get(row["strategy_id"])
    if current is None:
        return "absent"
    if not current["enabled"]:
        return current.get("disabled_reason") or "disabled"
    if current["version"] != row["version"]:
        return "version_mismatch"
    return ""


def positive(meta):
    rows = [
        r
        for r in meta["resolved_config"]["allocations"]
        if r["enabled"] and r["allocation"] > 0
    ]
    if len({r["strategy_id"] for r in rows}) != len(rows):
        raise ValueError("duplicate allocation")
    return rows


def inventory(sessions, counts, roster, pin):
    observed, before = counts
    for s in sessions:
        m = s.meta
        cfg = m["resolved_config"]
        status = {r["strategy_id"]: r for r in m.get("strategy_status", [])}
        model = next(
            x["entry_model"]
            for x in cfg["scenarios"]
            if x["scenario_id"] == cfg["primary_scenario"]
        )
        for row in positive(m):
            sid = row["strategy_id"]
            st = status.get(sid, {})
            yield {
                **s.identity(),
                "last_session": s is sessions[-1],
                "revision": m.get("code_revision"),
                "pinned_revision": pin,
                "config_sha256": m.get("config_sha256"),
                "data_release_id": m.get("data_release_id"),
                "snapshot_sha256": (m.get("data_snapshot") or {}).get(
                    "snapshot_sha256"
                ),
                "provider": cfg["data"]["provider"],
                "observed_provider": (m.get("data_snapshot") or {}).get("provider_id"),
                "history_start": m.get("history_start"),
                "computation_contract_hash": m.get("computation_contract_hash"),
                "runtime_config_sha256": m.get("runtime_config_sha256"),
                "primary_scenario": cfg["primary_scenario"],
                "execution_contract": json.dumps(
                    m.get("execution_contract"), sort_keys=True, allow_nan=False
                ),
                "risk_contract": json.dumps(
                    cfg.get("portfolio_risk"), sort_keys=True, allow_nan=False
                ),
                "signal_expectation": st.get("signal_expectation"),
                "evidence_class": m.get("evidence_class"),
                "run_state": row.get("run_state"),
                "book_kind": m["book_kind"],
                "strategy_id": sid,
                "version": row["version"],
                "allocation": row["allocation"],
                "roster_limit": roster_limit(row, roster),
                "observed_names": observed.get((m["trade_date"], sid)),
                "pre_sizing_count": (
                    before[m["trade_date"]].get((sid, row["version"]), 0)
                    if m["trade_date"] in before
                    else None
                ),
                "current_signals": st.get("current_signal_count"),
                "orders": st.get("planned_order_count"),
                "status": st.get("status"),
                "reason": st.get("reason") or st.get("zero_signal_reason_code"),
                "entry_model": model,
                **card_info(
                    m.get("code_revision"), sid, row["version"], sessions[-1].day.date()
                ),
            }


def filter_plans(sessions, roster, *, exclude=None, latency_seconds=0):
    """Only change incoming orders. Compute timing before filtering any sleeves."""
    if latency_seconds < 0:
        raise ValueError("negative latency")
    output, evidence = [], []
    for s in sessions:
        orders = s.orders
        if orders.empty:
            output.append(s)
            continue
        model, _ = contract(s.meta)
        minute = {"next_open": 25, "next_vwap": 30}[model.entry_model]
        cutoff = s.planned.tz_localize("Asia/Shanghai") + pd.Timedelta(
            hours=9, minutes=minute
        )
        ready = s.ready
        snapshot = (s.meta.get("data_snapshot") or {}).get("snapshot_sha256")
        bound = all(
            re.fullmatch(r"[0-9a-f]{64}", value or "")
            for value in (
                snapshot,
                s.meta.get("config_sha256"),
                s.meta.get("data_release_id"),
            )
        )
        if not bound or not re.fullmatch(
            r"[0-9a-f]{40}", s.meta.get("code_revision") or ""
        ):
            reason = "incomplete_identity"
        elif ready is None or s.scope != "full":
            reason = "unverified"
        elif ready + pd.Timedelta(seconds=latency_seconds) >= cutoff:
            reason = "late"
        else:
            reason = "timing_only"
        active = {r["strategy_id"]: r for r in positive(s.meta)}
        if not set(orders.strategy_id) <= set(active):
            raise ValueError("order outside frozen budget")
        versions = orders.strategy_id.map({k: r["version"] for k, r in active.items()})
        if (
            orders[["strategy_version", "entry_model", "signal_date"]]
            .isna()
            .any()
            .any()
            or not versions.eq(orders.strategy_version).all()
            or not orders.entry_model.eq(model.entry_model).all()
            or not pd.to_datetime(orders.signal_date).eq(s.day).all()
        ):
            raise ValueError("order does not match the frozen contract")
        if exclude == "restricted":
            remove = {sid for sid, r in active.items() if roster_limit(r, roster)}
        else:
            remove = {exclude} if exclude else set()
        kept = (
            orders[~orders.strategy_id.isin(remove)]
            if reason == "timing_only"
            else orders.iloc[:0]
        )
        output.append(replace(s, orders=kept.copy()))
        evidence.append(
            {
                **s.identity(),
                "ready_at": ready,
                "scope": s.scope,
                "cutoff": cutoff,
                "latency_seconds": latency_seconds,
                "model": model.entry_model,
                "timing": reason,
                "planned": len(orders),
                "retained": len(kept),
                "pending": s is sessions[-1],
            }
        )
    return output, evidence


def pilot(sessions, roster, bars, calendar, latency_seconds):
    base = replay(sessions, bars, calendar, Case("original"))
    checks = reproduction(sessions, base)
    if not checks or not all(day["passed"] for day in checks):
        raise ValueError("frozen cash, holdings or orders do not reconcile")
    names = sorted({r["strategy_id"] for s in sessions for r in positive(s.meta)})
    results = []
    for exclude in [None, "restricted", *names]:
        path, timing = filter_plans(
            sessions, roster, exclude=exclude, latency_seconds=latency_seconds
        )
        if not exclude:
            baseline_timing = timing
        for change in ["baseline", "double_cost"] if not exclude else ["baseline"]:
            result = replay(path, bars, calendar, Case("intent", change))
            daily = pd.DataFrame(result["paths"])
            net = (1 + daily.net_return).prod() - 1
            results.append(
                dict(
                    book=sessions[0].book,
                    omit=exclude or "none",
                    cost=change,
                    pending_intents=sum(x["planned"] for x in timing if x["pending"]),
                    original_intents=sum(
                        x["planned"] for x in timing if not x["pending"]
                    ),
                    retained_intents=sum(
                        x["retained"] for x in timing if not x["pending"]
                    ),
                    sample=(
                        "no_intents"
                        if not any(x["planned"] for x in timing if not x["pending"])
                        else "no_buys"
                        if daily.buy_notional_cny.sum() == 0
                        else "no_sells"
                        if daily.sell_notional_cny.sum() == 0
                        else "two_sided"
                    ),
                    net_return=net,
                    fees_cny=daily.fees_cny.sum(),
                    buy_cny=daily.buy_notional_cny.sum(),
                    sell_cny=daily.sell_notional_cny.sum(),
                    rejected=daily.rejected.sum(),
                    last_equity_cny=daily.equity_cny.iloc[-1],
                    delta_vs_full=net - results[0]["net_return"] if results else 0.0,
                )
            )
    return results, checks, baseline_timing


def run(args):
    registry = {
        r["strategy_id"]: r for r in _strategy_rows("unified_portfolio_v1", ROOT)
    }
    pins = {f: rev for f, _, rev in runtime_pins()}
    hashes = json.loads(args.hashes.read_text(encoding="utf-8"))
    receipts = [
        json.loads(x)
        for x in args.receipts.read_text(encoding="utf-8").splitlines()
        if x.strip()
    ]
    # Limit the timing sensitivity to full, verified artifact receipts. A receipt
    # export must come from a trusted collector, not from a self-attested clock.
    verified = [
        r
        for r in receipts
        if r.get("scope") == "full"
        and re.fullmatch(r"sha256:[a-f0-9]{64}", r.get("artifact_sha256", ""))
        and re.fullmatch(
            r"https://github[.]com/yuping322/short-alpha-admission/actions/runs/\d+/artifacts/\d+",
            r.get("source", ""),
        )
    ]
    tables = defaultdict(list)
    pilots = set(args.pilot)
    if pilots:
        if args.market is None:
            raise ValueError("--pilot requires --market")
        bars = pd.read_parquet(args.market / "bars.parquet").rename(
            columns={"volume_shares": "volume", "is_st_pit": "is_st_static"}
        )
        bars["trade_date"] = pd.to_datetime(bars.trade_date)
        days = pd.read_csv(args.market / "calendar.csv")
        calendar = pd.DatetimeIndex(
            pd.to_datetime(days.loc[days.is_open.eq(1), "trade_date"])
        )
    for workflow, book, _, asset in ledger_inventory():
        path = args.archives / asset
        if digest(path.read_bytes()) != hashes[asset]:
            raise ValueError(f"release digest mismatch: {asset}")
        sessions = read_book(path, verified)
        last = sessions[-1]
        if last.book != book or last.meta.get("code_revision") != pins[workflow]:
            raise ValueError(f"release mismatch: {book} vs {workflow}")
        if last.day.date() != args.as_of or sessions[0].meta.get("previous_session"):
            raise ValueError(f"unexpected book boundaries: {book}")
        for a, b in zip(sessions, sessions[1:]):
            if (
                Path(b.meta.get("previous_session") or "").name
                != f"trade_date={a.day.date()}"
            ):
                raise ValueError("broken session chain")
        counts = archived_counts(path, sessions)
        rows = list(inventory(sessions, counts, registry, pins[workflow]))
        tables["version_map"].extend(rows)
        current = [r for r in rows if r["last_session"]]
        tables["current"].extend(current)
        tables["books"].append(
            dict(
                book=book,
                workflow=workflow,
                release_sha256=hashes[asset],
                sessions=len(sessions),
                files=sum(len(s.meta["artifacts"]) for s in sessions),
                revision=pins[workflow],
                netted=last.netted,
                positive=len(current),
                restricted=sum(bool(r["roster_limit"]) for r in current),
                restricted_weight=sum(
                    r["allocation"] for r in current if r["roster_limit"]
                ),
            )
        )
        if book in pilots:
            if book not in {"live_pure_equity_v0140", "live_pure_equity_v0142"}:
                raise ValueError("only static pilot books supported")
            paths, checks, timing = pilot(
                sessions, registry, bars, calendar, args.latency_seconds
            )
            tables["sensitivity"].extend(paths)
            tables["reproduction"].extend(checks)
            tables["timing"].extend(timing)
            pilots.remove(book)
    if pilots or not tables["current"]:
        raise ValueError(f"empty inventory or unknown pilots {pilots}")
    # Keep different editions of a card separate even if their public IDs match.
    frame = pd.DataFrame(tables["current"])
    for _, group in frame.groupby(
        ["strategy_id", "version", "card_sha256"], dropna=False
    ):
        first = group.iloc[0]
        tables["strategies"].append(
            {
                **{
                    k: first.get(k)
                    for k in (
                        "strategy_id",
                        "version",
                        "card_sha256",
                        "window_status",
                        "roster_limit",
                        "tried",
                        "selected",
                        "census",
                        "family",
                        "card_entry",
                    )
                },
                "book_count": group.book.nunique(),
                "books": "|".join(sorted(group.book.unique())),
                "execution_models": "|".join(sorted(group.entry_model.unique())),
                "revisions": "|".join(sorted(group.revision.dropna().unique())),
                "status": "research_only"
                if first.roster_limit
                else "requires_independent_review",
            }
        )
    inputs = [args.receipts, args.hashes, Path(__file__)]
    if args.pilot:
        inputs += [args.market / "calendar.csv", args.market / "bars.parquet"]
    summary = {
        "analysis": "archived_intent_diagnostic_only",
        "as_of": str(args.as_of),
        "review_head": git("rev-parse", "HEAD").decode().strip(),
        "inputs": {p.name: digest(p.read_bytes()) for p in inputs},
        "roster_sha256": digest(
            json.dumps(registry, sort_keys=True, allow_nan=False).encode()
        ),
        "latency_seconds": args.latency_seconds,
        "rows": {k: len(v) for k, v in tables.items()},
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.exists():
        raise FileExistsError(args.output)
    with TemporaryDirectory(dir=args.output.parent) as temp:
        stage = Path(temp) / "report"
        for name, rows in tables.items():
            if rows:
                atomic_write_csv(
                    pd.DataFrame(rows), stage / (name + ".csv"), encoding="utf-8-sig"
                )
        atomic_write_json(stage / "summary.json", summary)
        stage.rename(args.output)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for flag in ("archives", "hashes", "receipts", "output"):
        ap.add_argument("--" + flag, type=Path, required=True)
    ap.add_argument("--as-of", type=date.fromisoformat, required=True)
    ap.add_argument("--market", type=Path)
    ap.add_argument("--pilot", action="append", default=[])
    ap.add_argument("--latency-seconds", type=int, default=0)
    run(ap.parse_args())


if __name__ == "__main__":
    main()
