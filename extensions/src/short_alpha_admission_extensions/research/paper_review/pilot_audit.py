"""Isolated G0-G2 pilot audit & independent shadow reconciliation CLI.

Reads frozen paper books read-only (never mutating ledgers, configs, schedules,
or tags), locks data-line snapshot and portfolio-line budget evidence, checks
per-decision candidate -> passport -> research_only -> budget -> plan -> fill
-> independent shadow settlement, and runs both:
  1. original_research_control
  2. remove_research_only_cash (drops research_only sleeves; leaves budget in cash)
"""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
import tarfile
from typing import Any

import pandas as pd

from short_alpha_admission.config.passport_verify import verify_admission_passport
from short_alpha_admission.contracts.portfolio_release import load_portfolio_release
from short_alpha_admission.infrastructure.files import (
    atomic_write_csv,
    atomic_write_json,
    sha256_file,
)

from .evidence import (
    PATTERN,
    phase_for_order_model,
    read_book,
)
from .replay import research_only_strategy_ids
from .shadow_ledger import recalculate_recorded_book_independent


def _read_qdata_pin(pin_file: Path | None) -> dict[str, Any]:
    if pin_file is None or not pin_file.exists():
        return dict(status="MISSING", pin_file=str(pin_file) if pin_file else "", commit="", raw="")
    raw = pin_file.read_text(encoding="utf-8").strip()
    commit = ""
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "quant-data-platform" in line and "@" in line:
            commit = line.rsplit("@", 1)[-1].strip()
            break
    return dict(
        status="LOCKED" if commit else "UNPINNED",
        pin_file=str(pin_file),
        pin_sha256=sha256_file(pin_file),
        commit=commit,
        raw=raw,
    )


def _read_optional_session_tables(book_path: Path) -> dict[str, dict[str, bytes]]:
    wanted = {"signals.parquet", "strategy_status.csv", "data_health.parquet", "risk_projection.parquet"}
    by_day: dict[str, dict[str, bytes]] = {}
    if book_path.is_dir():
        for p in sorted(book_path.glob("sessions/trade_date=*/*")):
            if p.name in wanted:
                day = p.parent.name.removeprefix("trade_date=")
                by_day.setdefault(day, {})[p.name] = p.read_bytes()
    else:
        with tarfile.open(book_path, "r:*") as archive:
            for item in archive:
                if item.isfile() and Path(item.name).name in wanted:
                    m = PATTERN.search(item.name)
                    if m:
                        day, fname = m.groups()
                        f = archive.extractfile(item)
                        if f is not None:
                            by_day.setdefault(day, {})[fname] = f.read()
    return by_day


def _verify_portfolio_release_evidence(
    release_path: Path | None,
) -> dict[str, Any]:
    if release_path is None:
        return dict(
            status="BLOCKED",
            reason="missing_portfolio_release_evidence",
            release_path="",
            decision_sha256="",
            budgets={},
        )
    if not release_path.exists():
        return dict(
            status="BLOCKED",
            reason="portfolio_release_file_not_found",
            release_path=str(release_path),
            decision_sha256="",
            budgets={},
        )
    try:
        rel = load_portfolio_release(release_path, verify_decision_sha=True)
        budgets = {
            str(item.strategy_id): float(item.budget)
            for item in getattr(rel, "allocations", [])
        }
        return dict(
            status="VERIFIED",
            reason="",
            release_path=str(release_path),
            release_sha256=sha256_file(release_path),
            decision_sha256=str(getattr(rel, "decision_sha256", "")),
            budgets=budgets,
        )
    except Exception as exc:
        return dict(
            status="BLOCKED",
            reason=f"portfolio_release_rejected:{exc}",
            release_path=str(release_path),
            decision_sha256="",
            budgets={},
        )


def _check_passport(strategy_id: str, passports_dir: Path | None) -> dict[str, Any]:
    if passports_dir is None or not passports_dir.exists():
        return dict(passport_status="MISSING", passport_path="", passport_reason="missing_passports_dir")
    candidates = [
        passports_dir / f"{strategy_id}.json",
        passports_dir / f"{strategy_id}_passport.json",
    ]
    found = next((p for p in candidates if p.exists()), None)
    if found is None:
        return dict(passport_status="MISSING", passport_path="", passport_reason="missing_passport")
    res = verify_admission_passport(found)
    return dict(
        passport_status="PASS" if res.valid else "REJECTED",
        passport_path=str(found),
        passport_reason="" if res.valid else "; ".join(res.errors),
    )


def audit_pilot_books(
    book_paths: list[Path],
    *,
    receipts: list[dict[str, Any]] | None = None,
    portfolio_release: Path | None = None,
    passports_dir: Path | None = None,
    qdata_pin_file: Path | None = None,
    project_root: Path | None = None,
) -> dict[str, Any]:
    """Run full isolated G0-G2 pilot audit across the supplied frozen paper books."""
    receipts = list(receipts or [])
    ro_ids = research_only_strategy_ids(project_root)
    qdata_lock = _read_qdata_pin(qdata_pin_file)
    fpe_lock = _verify_portfolio_release_evidence(portfolio_release)

    version_rows: list[dict[str, Any]] = []
    chain_rows: list[dict[str, Any]] = []
    timing_rows: list[dict[str, Any]] = []
    shadow_rows: list[dict[str, Any]] = []
    arm_summary_rows: list[dict[str, Any]] = []
    first_divergences: list[dict[str, Any]] = []
    verdicts: dict[str, dict[str, Any]] = {}

    for book_path in book_paths:
        sessions = read_book(book_path, receipts)
        book = sessions[0].book
        book_sha = sha256_file(book_path) if book_path.is_file() else ""
        extra_by_day = _read_optional_session_tables(book_path)

        revisions = sorted({str(s.meta.get("code_revision") or "unknown") for s in sessions})
        data_releases = [str(s.meta.get("data_release_id") or "") for s in sessions]
        cfg_last = sessions[-1].meta.get("resolved_config") or {}
        allocs = [a for a in cfg_last.get("allocations", []) if float(a.get("allocation", 0.0)) > 0]
        book_ro_strategies = sorted(a["strategy_id"] for a in allocs if a["strategy_id"] in ro_ids)
        ro_budget_total = sum(float(a["allocation"]) for a in allocs if a["strategy_id"] in ro_ids)
        eligible_budget_total = sum(float(a["allocation"]) for a in allocs if a["strategy_id"] not in ro_ids)

        # 1. Version map + passport + research_only + FPE budget lock
        missing_passports = []
        for a in allocs:
            sid = str(a["strategy_id"])
            pp = _check_passport(sid, passports_dir)
            if pp["passport_status"] != "PASS":
                missing_passports.append(sid)
            fpe_budget = fpe_lock["budgets"].get(sid) if fpe_lock["status"] == "VERIFIED" else None
            version_rows.append(dict(
                book=book,
                book_artifact=book_path.name,
                book_sha256=book_sha,
                strategy_id=sid,
                strategy_version=str(a.get("version") or "v1"),
                recorded_allocation=float(a["allocation"]),
                fpe_budget=fpe_budget,
                fpe_status=fpe_lock["status"],
                fpe_reason=fpe_lock["reason"],
                research_only=sid in ro_ids,
                unified_eligible=sid not in ro_ids,
                passport_status=pp["passport_status"],
                passport_reason=pp["passport_reason"],
                qdata_pin_commit=qdata_lock["commit"],
                code_revisions="|".join(revisions),
                session_count=len(sessions),
                first_session=str(sessions[0].day.date()),
                last_session=str(sessions[-1].day.date()),
            ))

        # 2. Per-decision chain & order-type-aware timing audit
        missing_preopen_sessions = 0
        late_preopen_sessions = 0
        verified_preopen_sessions = 0
        total_fill_buys = 0
        total_fill_sells = 0
        total_rejects = 0
        non_qdata_sources: set[str] = set()
        unknown_fingerprints = 0
        builder_failures = 0

        for s in sessions:
            day_str = str(s.day.date())
            extra = extra_by_day.get(day_str, {})
            entry_model = s.entry_model
            planned_entry = s.planned

            # Check strategy status & candidates
            st_df = (
                pd.read_csv(io.BytesIO(extra["strategy_status.csv"]))
                if "strategy_status.csv" in extra
                else pd.DataFrame()
            )
            if not st_df.empty and "execution_status" in st_df.columns:
                builder_failures += int((st_df["execution_status"] != "SUCCEEDED").sum())

            # Source provenance check from planned_orders
            if not s.orders.empty:
                if "source_artifact" in s.orders.columns:
                    for val in s.orders["source_artifact"].dropna().astype(str).unique():
                        if not val.startswith("qdata"):
                            non_qdata_sources.add(val)
                if "source_fingerprint" in s.orders.columns:
                    unknown_fingerprints += int(
                        s.orders["source_fingerprint"].fillna("unknown").astype(str).eq("unknown").sum()
                    )

            # Timing audit for sessions that generated orders
            has_plan = not s.orders.empty
            created_phase = phase_for_order_model(s.created, planned_entry, entry_model) if has_plan else "no_plan"
            verified_phase = phase_for_order_model(s.ready, planned_entry, entry_model) if has_plan else "no_plan"
            timing_block_reason = ""
            if has_plan:
                if s.ready is None:
                    missing_preopen_sessions += 1
                    timing_block_reason = "missing_independent_visible_at_receipt"
                elif verified_phase != "before_open":
                    late_preopen_sessions += 1
                    timing_block_reason = f"late_for_{entry_model}:{verified_phase}"
                else:
                    verified_preopen_sessions += 1

            timing_rows.append(dict(
                book=book,
                signal_date=day_str,
                planned_entry=str(planned_entry.date()) if pd.notna(planned_entry) else "",
                entry_model=entry_model,
                plan_sha256=s.digest,
                data_release_id=str(s.meta.get("data_release_id") or ""),
                code_revision=str(s.meta.get("code_revision") or ""),
                created_at=s.created.isoformat(),
                known_at=s.latest("known_at").isoformat() if s.latest("known_at") is not None else "",
                decision_at=s.latest("decision_at").isoformat() if s.latest("decision_at") is not None else "",
                visible_at=s.visible.isoformat() if s.visible is not None else "",
                ready_at=s.ready.isoformat() if s.ready is not None else "",
                created_order_phase=created_phase,
                verified_order_phase=verified_phase,
                planned_order_count=len(s.orders),
                netted_order_count=len(s.net),
                timing_status="BLOCKED" if timing_block_reason else ("NO_PLAN" if not has_plan else "VERIFIED_PREOPEN"),
                timing_block_reason=timing_block_reason,
            ))

            # Decision chain rows per positive-budget strategy on each day
            st_lookup = {}
            if not st_df.empty and "strategy_id" in st_df.columns:
                st_lookup = {str(r["strategy_id"]): r for r in st_df.to_dict("records")}

            fills_by_sid: dict[str, int] = {}
            rejects_by_sid: dict[str, int] = {}
            if not s.fills.empty:
                for frow in s.fills.to_dict("records"):
                    status = str(frow.get("execution_status") or "")
                    act = str(frow.get("action") or "").upper()
                    if status == "FILLED":
                        if act == "BUY":
                            total_fill_buys += 1
                        elif act == "SELL":
                            total_fill_sells += 1
                    elif status == "REJECTED":
                        total_rejects += 1
                    for leg in json.loads(frow.get("strategy_allocations") or "[]"):
                        lsid = str(leg["strategy_id"])
                        if status == "FILLED":
                            fills_by_sid[lsid] = fills_by_sid.get(lsid, 0) + 1
                        elif status == "REJECTED":
                            rejects_by_sid[lsid] = rejects_by_sid.get(lsid, 0) + 1

            for a in allocs:
                sid = str(a["strategy_id"])
                st = st_lookup.get(sid, {})
                planned_cnt = int((s.orders["strategy_id"] == sid).sum()) if not s.orders.empty else 0
                chain_rows.append(dict(
                    book=book,
                    trade_date=day_str,
                    strategy_id=sid,
                    budget=float(a["allocation"]),
                    research_only=sid in ro_ids,
                    passport_status=_check_passport(sid, passports_dir)["passport_status"],
                    fpe_status=fpe_lock["status"],
                    candidate_count=int(st.get("current_signal_count", 0)) if pd.notna(st.get("current_signal_count")) else 0,
                    zero_signal_reason=str(st.get("zero_signal_reason_code") or "") if pd.notna(st.get("zero_signal_reason_code")) else "",
                    planned_orders=planned_cnt,
                    filled_legs_today=fills_by_sid.get(sid, 0),
                    rejected_legs_today=rejects_by_sid.get(sid, 0),
                    entry_model=entry_model,
                    verified_order_phase=verified_phase if planned_cnt > 0 else "no_plan",
                ))

        # 3. Independent Shadow Recalculation (ZERO reuse of settle_account!)
        # Arm A: Original Research Control
        arm_orig = recalculate_recorded_book_independent(sessions, exclude_strategies=frozenset())
        # Arm B: Remove research_only, keep freed budget in cash (zero reallocation)
        arm_diag = recalculate_recorded_book_independent(sessions, exclude_strategies=ro_ids)

        shadow_rows.extend(arm_orig["daily"])
        shadow_rows.extend(arm_diag["daily"])
        if arm_orig["first_divergence"] is not None:
            first_divergences.append(arm_orig["first_divergence"])

        orig_start_eq = float(sessions[0].nav.iloc[0]["opening_equity_cny"])
        for arm_name, res in [
            ("original_research_control", arm_orig),
            ("remove_research_only_cash", arm_diag),
        ]:
            df_arm = pd.DataFrame(res["daily"])
            cum_ret = (res["ending_equity_cny"] / orig_start_eq - 1.0) if orig_start_eq > 0 else 0.0
            arm_summary_rows.append(dict(
                book=book,
                arm=arm_name,
                sessions=len(df_arm),
                starting_equity_cny=orig_start_eq,
                ending_equity_cny=res["ending_equity_cny"],
                ending_cash_cny=res["ending_cash_cny"],
                ending_cash_weight=res["ending_cash_cny"] / res["ending_equity_cny"] if res["ending_equity_cny"] > 0 else 1.0,
                cumulative_return=cum_ret,
                total_fees_cny=float(df_arm["shadow_fees_cny"].sum()),
                total_buy_notional_cny=float(df_arm["shadow_buy_notional_cny"].sum()),
                total_sell_notional_cny=float(df_arm["shadow_sell_notional_cny"].sum()),
                max_abs_gap_equity_cny=float(df_arm["abs_gap_equity_cny"].max()),
                max_abs_gap_cash_cny=float(df_arm["abs_gap_cash_cny"].max()),
                max_abs_gap_fees_cny=float(df_arm["abs_gap_fees_cny"].max()),
                excluded_fill_legs=int(df_arm["excluded_fill_legs"].sum()),
                research_only_budget_removed=ro_budget_total if arm_name == "remove_research_only_cash" else 0.0,
                remaining_eligible_budget=eligible_budget_total if arm_name == "remove_research_only_cash" else (ro_budget_total + eligible_budget_total),
                shadow_reconcile_passed=bool(res["all_passed"]),
            ))

        # 4. G0-G2 Gate Verdicts (strict, evidence-grounded, never over-claiming)
        g0_blockers = []
        if len(revisions) > 1:
            g0_blockers.append(f"multi_code_revision_drift:{','.join(r[:7] for r in revisions)}")
        if book_ro_strategies:
            g0_blockers.append(f"research_only_budget_occupied:{ro_budget_total:.0%}({','.join(book_ro_strategies)})")
        if missing_passports:
            g0_blockers.append(f"missing_strategy_passports:{','.join(missing_passports)}")
        if fpe_lock["status"] != "VERIFIED":
            g0_blockers.append(f"fpe_budget_evidence:{fpe_lock['reason']}")

        g1_blockers = []
        if non_qdata_sources:
            g1_blockers.append(f"non_qdata_source_artifact:{','.join(sorted(non_qdata_sources))}")
        if unknown_fingerprints > 0:
            g1_blockers.append(f"unknown_source_fingerprint_rows:{unknown_fingerprints}")
        if builder_failures > 0:
            g1_blockers.append(f"shadow_or_active_builder_failures:{builder_failures}")
        if book == "live_pure_equity_v0142":
            g1_blockers.append("unexplained_zero_signal_days_without_fixed_review_calendar_anchor")

        g2_blockers = []
        if not arm_orig["all_passed"]:
            g2_blockers.append("independent_shadow_accounting_mismatch")
        if missing_preopen_sessions > 0:
            g2_blockers.append(f"missing_preopen_visible_receipts:{missing_preopen_sessions}_sessions")
        if late_preopen_sessions > 0:
            g2_blockers.append(f"late_preopen_sessions:{late_preopen_sessions}_sessions")
        if total_fill_sells == 0:
            g2_blockers.append("zero_observed_live_paper_sells_exit_unverified_on_archive")

        verdicts[book] = dict(
            book=book,
            sessions=len(sessions),
            code_revisions=revisions,
            data_release_count=len(set(data_releases)),
            qdata_pin_commit=qdata_lock["commit"],
            research_only_strategies=book_ro_strategies,
            research_only_budget=ro_budget_total,
            eligible_budget=eligible_budget_total,
            observed_buys=total_fill_buys,
            observed_sells=total_fill_sells,
            observed_rejects=total_rejects,
            verified_preopen_sessions=verified_preopen_sessions,
            missing_preopen_sessions=missing_preopen_sessions,
            late_preopen_sessions=late_preopen_sessions,
            independent_shadow_reconcile_passed=bool(arm_orig["all_passed"]),
            G0=dict(status="BLOCKED" if g0_blockers else "PASS", blockers=g0_blockers),
            G1=dict(status="BLOCKED" if g1_blockers else "PASS", blockers=g1_blockers),
            G2=dict(
                status="BLOCKED" if g2_blockers else "PASS",
                shadow_accounting_status="PASS" if arm_orig["all_passed"] else "FAIL",
                blockers=g2_blockers,
            ),
        )

    return dict(
        qdata_lock=qdata_lock,
        fpe_lock=fpe_lock,
        version_map=version_rows,
        decision_chain=chain_rows,
        timing_audit=timing_rows,
        shadow_reconciliation=shadow_rows,
        arm_comparison=arm_summary_rows,
        first_divergences=first_divergences,
        verdicts=verdicts,
    )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--book", type=Path, nargs="+", required=True, help="Frozen paper book tarball(s) or directories")
    p.add_argument("--output", type=Path, required=True, help="Fresh isolated output directory (must not exist)")
    p.add_argument("--receipts", type=Path, nargs="*", default=[], help="Independent pre-open witness receipts JSONL")
    p.add_argument("--portfolio-release", type=Path, default=None, help="Optional FPE portfolio_release.json to lock")
    p.add_argument("--passports-dir", type=Path, default=None, help="Optional directory containing StrategyPassport JSONs")
    p.add_argument("--qdata-pin-file", type=Path, default=Path("requirements-qdata.txt"), help="QData pin file")
    args = p.parse_args(argv)

    for b in args.book:
        if b.is_dir() and args.output.resolve().is_relative_to(b.resolve()):
            raise ValueError("output must be outside paper book")

    receipts: list[dict[str, Any]] = []
    for rp in args.receipts:
        for line in rp.read_text(encoding="utf-8").splitlines():
            if line.strip():
                receipts.append(json.loads(line))

    res = audit_pilot_books(
        args.book,
        receipts=receipts,
        portfolio_release=args.portfolio_release,
        passports_dir=args.passports_dir,
        qdata_pin_file=args.qdata_pin_file if args.qdata_pin_file.exists() else None,
    )

    args.output.mkdir(parents=True, exist_ok=False)
    for name in ("version_map", "decision_chain", "timing_audit", "shadow_reconciliation", "arm_comparison"):
        rows = res[name]
        if rows:
            atomic_write_csv(pd.DataFrame(rows), args.output / f"{name}.csv", encoding="utf-8-sig")
    atomic_write_json(args.output / "first_divergence.json", dict(divergences=res["first_divergences"]))
    atomic_write_json(args.output / "g0_g2_verdict.json", res["verdicts"])
    summary = dict(
        qdata_lock=res["qdata_lock"],
        fpe_lock=res["fpe_lock"],
        books=list(res["verdicts"].keys()),
        first_divergence_count=len(res["first_divergences"]),
        verdicts={
            b: {g: v[g]["status"] for g in ("G0", "G1", "G2")}
            for b, v in res["verdicts"].items()
        },
    )
    atomic_write_json(args.output / "summary.json", summary)
    print(json.dumps(summary, indent=2, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
