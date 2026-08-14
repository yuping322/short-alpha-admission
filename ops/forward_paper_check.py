#!/usr/bin/env python3
"""Read-only operational check for one frozen forward-paper session.

The first session normally has no fills because it only creates T+1 orders.
From the second session onward this report makes the required operational
checks explicit: fill rate, board-lot rejections, capital use and first PnL.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

PROJECT = Path(__file__).resolve().parents[1]
from short_alpha_admission.artifacts import computation_source_hash, source_tree_hash
from short_alpha_admission.infrastructure.files import sha256_file
from short_alpha_admission.paper.book import read_book_closure, strategy_card_hashes
from short_alpha_admission.paper.evidence import SAME_DAY_FORWARD, session_evidence_class


def _frame(path: Path) -> pd.DataFrame:
    return pd.read_parquet(path) if path.exists() else pd.DataFrame()


def _model_filled_notional(fills: pd.DataFrame) -> pd.Series:
    """Value execution coverage before paper-price slippage and bound it by budget."""
    requested = pd.to_numeric(fills.get("requested_notional", 0.0), errors="coerce").fillna(0.0)
    if {"filled_shares", "model_entry_price"}.issubset(fills.columns):
        covered = (
            pd.to_numeric(fills["filled_shares"], errors="coerce").fillna(0.0)
            * pd.to_numeric(fills["model_entry_price"], errors="coerce").fillna(0.0)
        )
    elif "fill_ratio" in fills:
        covered = pd.to_numeric(fills["fill_ratio"], errors="coerce").fillna(0.0).clip(0.0, 1.0) * requested
    else:
        actual = pd.to_numeric(fills.get("filled_notional", 0.0), errors="coerce").fillna(0.0)
        covered = actual.where(actual.le(requested), requested)
    return covered.clip(lower=0.0).where(covered.le(requested), requested)


_SESSION_ARTIFACTS = (
    "data_health.parquet", "strategy_status.csv", "signals.parquet",
    "planned_orders.parquet", "fills.parquet", "holdings.parquet",
    "daily_pnl.parquet", "portfolio_daily_pnl.parquet", "deviation_summary.csv",
)
_FORWARD_CONTEXT_ARTIFACTS = (
    "regime_snapshot.json", "activation_candidate_plan.csv", "regime_check_manifest.json",
)


def _session_integrity(book: Path, sessions: list[Path], book_kind: str) -> dict[str, object]:
    """Validate immutable daily evidence before it counts toward the sample gate."""
    issues: list[dict[str, object]] = []
    complete = 0
    qualifying_forward = 0
    evidence_class_counts: dict[str, int] = {}
    for session in sessions:
        evidence_class = session_evidence_class(session)
        evidence_class_counts[evidence_class] = evidence_class_counts.get(evidence_class, 0) + 1
        missing = [name for name in _SESSION_ARTIFACTS if not (session / name).is_file()]
        if str(book_kind).upper() == "FORWARD":
            missing.extend(name for name in _FORWARD_CONTEXT_ARTIFACTS if not (session / name).is_file())
            regime_manifest_path = session / "regime_check_manifest.json"
            if regime_manifest_path.is_file():
                try:
                    regime_payload = json.loads(regime_manifest_path.read_text(encoding="utf-8"))
                    if regime_payload.get("status") == "BLOCK":
                        issues.append({"session": session.name, "reason": "regime_data_blocked"})
                except (OSError, json.JSONDecodeError):
                    issues.append({"session": session.name, "reason": "invalid_regime_manifest"})
        manifest_path = session / "manifest.json"
        manifest = {}
        if not manifest_path.is_file():
            missing.append("manifest.json")
        else:
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                issues.append({"session": session.name, "reason": "invalid_manifest"})
            artifact_hashes = manifest.get("artifacts", {}) or {}
            required_hashes = list(_SESSION_ARTIFACTS)
            if str(book_kind).upper() == "FORWARD":
                required_hashes.extend(_FORWARD_CONTEXT_ARTIFACTS)
            missing_hashes = [name for name in required_hashes if name not in artifact_hashes]
            if missing_hashes:
                issues.append({"session": session.name, "reason": "missing_artifact_hashes", "artifacts": missing_hashes})
            for name, expected in artifact_hashes.items():
                artifact = session / name
                if artifact.is_file() and sha256_file(artifact) != str(expected):
                    issues.append({"session": session.name, "reason": "artifact_hash_mismatch", "artifact": name})
        manifest_date = str(manifest.get("trade_date", ""))[:10]
        session_date = session.name.removeprefix("trade_date=")[:10]
        if manifest_date and manifest_date != session_date:
            issues.append({"session": session.name, "reason": "manifest_date_mismatch", "manifest_trade_date": manifest_date})
        if manifest.get("status") != "COMPLETE":
            issues.append({"session": session.name, "reason": "non_complete_session", "status": manifest.get("status")})
        if missing:
            issues.append({"session": session.name, "reason": "missing_artifacts", "artifacts": sorted(set(missing))})
        elif not any(item.get("session") == session.name and item.get("reason") in {
            "invalid_manifest", "artifact_hash_mismatch", "missing_artifact_hashes",
            "manifest_date_mismatch", "non_complete_session", "regime_data_blocked",
            "invalid_regime_manifest",
        } for item in issues):
            complete += 1
            if str(book_kind).upper() == "FORWARD" and evidence_class == SAME_DAY_FORWARD:
                qualifying_forward += 1
    return {
        "session_count": len(sessions),
        "complete_session_count": complete,
        "qualifying_forward_session_count": qualifying_forward,
        "evidence_class_counts": evidence_class_counts,
        "incomplete_session_count": len(sessions) - complete,
        "issue_count": len(issues),
        "issues": issues[:50],
        "status": "PASS" if complete == len(sessions) else ("NOT_READY" if sessions else "NO_SESSIONS"),
    }


def build_report(session: Path, capital_base_cny: float) -> dict[str, object]:
    fills = _frame(session / "fills.parquet")
    pnl = _frame(session / "portfolio_daily_pnl.parquet")
    status_path = session / "strategy_status.csv"
    status = pd.read_csv(status_path) if status_path.exists() else pd.DataFrame()

    report: dict[str, object] = {
        "session": str(session),
        "signal_status": status.to_dict(orient="records") if not status.empty else [],
        "fill_count": int(len(fills)),
        "execution_status": {},
        "lot_too_small_count": 0,
        "lot_too_small_ratio": 0.0,
        "active_lot_too_small_count": 0,
        "active_lot_too_small_ratio": 0.0,
        "shadow_lot_too_small_count": 0,
        "shadow_lot_too_small_ratio": 0.0,
        "portfolio_capital_usage": 0.0,
        "active_requested_notional": 0.0,
        "active_fill_ratio": None,
        "shadow_fill_ratio": None,
        "active_notional_fill_ratio": None,
        "shadow_notional_fill_ratio": None,
        "portfolio_net_return": None,
    }
    if fills.empty:
        if not pnl.empty and "net_return" in pnl:
            report["portfolio_net_return"] = float(pd.to_numeric(pnl["net_return"], errors="coerce").fillna(0.0).sum())
        return report

    execution_status = fills.get("execution_status", pd.Series(dtype="object"))
    reject_reason = fills.get("reject_reason", pd.Series(dtype="object"))
    active = fills.get("run_state", pd.Series("ACTIVE", index=fills.index)).eq("ACTIVE")
    filled_notional = pd.to_numeric(fills.get("filled_notional", 0.0), errors="coerce").fillna(0.0)
    model_filled_notional = _model_filled_notional(fills)
    requested_notional = pd.to_numeric(fills.get("requested_notional", 0.0), errors="coerce").fillna(0.0)
    report["execution_status"] = execution_status.value_counts(dropna=False).to_dict()
    lot_too_small = reject_reason.eq("LOT_TOO_SMALL")
    report["lot_too_small_count"] = int(lot_too_small.sum())
    report["lot_too_small_ratio"] = float(lot_too_small.mean())
    report["active_lot_too_small_count"] = int((lot_too_small & active).sum())
    report["active_lot_too_small_ratio"] = float((lot_too_small & active).sum() / active.sum()) if active.any() else 0.0
    report["shadow_lot_too_small_count"] = int((lot_too_small & ~active).sum())
    report["shadow_lot_too_small_ratio"] = float((lot_too_small & ~active).sum() / (~active).sum()) if (~active).any() else 0.0
    report["portfolio_capital_usage"] = float(filled_notional[active].sum() / capital_base_cny)
    active_requested = float(requested_notional[active].sum())
    shadow = ~active
    shadow_requested = float(requested_notional[shadow].sum())
    report["active_requested_notional"] = active_requested
    report["active_fill_ratio"] = float(model_filled_notional[active].sum() / active_requested) if active_requested > 0 else None
    report["shadow_fill_ratio"] = float(model_filled_notional[shadow].sum() / shadow_requested) if shadow_requested > 0 else None
    report["active_notional_fill_ratio"] = float(filled_notional[active].sum() / active_requested) if active_requested > 0 else None
    report["shadow_notional_fill_ratio"] = float(filled_notional[shadow].sum() / shadow_requested) if shadow_requested > 0 else None
    if not pnl.empty and "net_return" in pnl:
        report["portfolio_net_return"] = float(pd.to_numeric(pnl["net_return"], errors="coerce").fillna(0.0).sum())
    return report


def daily_zero_signal_streak(book: Path, trade_date: str) -> int:
    """Count consecutive valid daily-strategy NO_SIGNAL sessions ending at T."""
    streak = 0
    target = str(trade_date)[:10]
    sessions = sorted((book / "sessions").glob("trade_date=*"), reverse=True)
    for session in sessions:
        date = session.name.removeprefix("trade_date=")[:10]
        if date > target:
            continue
        status_path = session / "strategy_status.csv"
        if not status_path.exists():
            break
        try:
            row = pd.read_csv(status_path).iloc[0]
        except Exception:
            break
        if str(row.get("signal_expectation", "daily")) != "daily":
            break
        if str(row.get("status", "")) != "NO_SIGNAL":
            break
        streak += 1
    return streak


def build_book_status(book: Path, project_root: Path = PROJECT) -> dict[str, object]:
    """Return a read-only readiness check, including a book with no sessions."""
    book = book.expanduser().resolve()
    config_path = book / "book_config.json"
    if not config_path.exists():
        return {"book": str(book), "status": "MISSING_BOOK", "session_count": 0}
    config = json.loads(config_path.read_text(encoding="utf-8"))
    sessions = sorted((book / "sessions").glob("trade_date=*") if (book / "sessions").exists() else [])
    expected_runtime = str(config.get("runtime_source_sha256", ""))
    actual_runtime = source_tree_hash(project_root / "src")
    expected_computation = str(config.get("computation_source_sha256", ""))
    actual_computation = computation_source_hash(project_root / "src")
    computation_match = bool(expected_computation) and expected_computation == actual_computation
    expected_cards = config.get("strategy_card_sha256")
    try:
        actual_cards = strategy_card_hashes(project_root, list(config.get("strategies") or [])) if expected_cards else None
    except Exception:
        actual_cards = None
    cards_match = expected_cards == actual_cards if expected_cards else None
    policy_path_value = config.get("activation_policy_path")
    expected_policy = str(config.get("activation_policy_sha256", ""))
    policy_path = Path(policy_path_value).expanduser() if policy_path_value else None
    policy_match = None
    if policy_path is not None:
        policy_match = policy_path.exists() and bool(expected_policy) and sha256_file(policy_path) == expected_policy
    integrity = _session_integrity(book, sessions, str(config.get("book_kind", "")))
    closure = read_book_closure(book)
    state_path = book / "state.json"
    try:
        pending_order_count = len(json.loads(state_path.read_text(encoding="utf-8")).get("pending_t_plus_1") or []) if state_path.is_file() else 0
    except (OSError, json.JSONDecodeError):
        pending_order_count = None
    if closure.get("status") == "INVALID_CLOSURE":
        status = "INVALID_CLOSURE"
    elif str(config.get("book_kind", "")).upper() == "FORWARD" and not computation_match:
        status = "INVALID_COMPUTATION"
    elif cards_match is False:
        status = "INVALID_CARDS"
    elif policy_match is False:
        status = "INVALID_POLICY"
    elif integrity["status"] == "NOT_READY":
        status = "INCOMPLETE_SESSIONS"
    elif not sessions:
        status = "READY_NO_SESSIONS"
    elif closure.get("status") == "CLOSED_AT_CUTOVER":
        status = "READY_CLOSED"
    else:
        status = "READY"
    return {
        "book": str(book),
        "status": status,
        "book_kind": config.get("book_kind"),
        "first_eligible_trade_date": config.get("first_eligible_trade_date"),
        "session_count": len(sessions),
        "last_trade_date": sessions[-1].name.removeprefix("trade_date=") if sessions else None,
        "profile_sha256": config.get("profile_sha256"),
        "expected_runtime_source_sha256": expected_runtime,
        "actual_runtime_source_sha256": actual_runtime,
        "runtime_match": expected_runtime == actual_runtime if expected_runtime else None,
        "expected_computation_source_sha256": expected_computation,
        "actual_computation_source_sha256": actual_computation,
        "computation_match": computation_match,
        "expected_strategy_card_sha256": expected_cards,
        "actual_strategy_card_sha256": actual_cards,
        "strategy_cards_match": cards_match,
        "activation_policy_path": str(policy_path) if policy_path else None,
        "expected_activation_policy_sha256": expected_policy or None,
        "actual_activation_policy_sha256": sha256_file(policy_path) if policy_path and policy_path.exists() else None,
        "activation_policy_match": policy_match,
        "session_integrity": integrity,
        "complete_session_count": integrity["complete_session_count"],
        "qualifying_forward_session_count": integrity["qualifying_forward_session_count"],
        "evidence_class_counts": integrity["evidence_class_counts"],
        "pending_order_count": pending_order_count,
        "book_closure": closure,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--book", required=True, type=Path)
    parser.add_argument("--trade-date")
    parser.add_argument("--capital-base-cny", type=float, default=10_000_000.0)
    parser.add_argument("--fail-on-lot-too-small", action="store_true")
    parser.add_argument(
        "--max-active-lot-too-small-ratio",
        type=float,
        default=0.0,
        help="fail when ACTIVE LOT_TOO_SMALL ratio exceeds this value; 0 disables the ratio gate",
    )
    parser.add_argument("--min-active-fill-ratio", type=float, default=0.0)
    parser.add_argument("--max-daily-zero-signal-streak", type=int, default=0,
                        help="fail when a daily strategy has this many consecutive valid NO_SIGNAL sessions; 0 disables")
    args = parser.parse_args()
    if not 0.0 <= args.max_active_lot_too_small_ratio <= 1.0:
        parser.error("--max-active-lot-too-small-ratio must be between 0 and 1")
    if args.trade_date:
        session = args.book / "sessions" / f"trade_date={args.trade_date}"
        if not session.exists():
            raise SystemExit(f"session not found: {session}")
        config_path = args.book / "book_config.json"
        if config_path.exists():
            try:
                config = json.loads(config_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                config = {}
            integrity = _session_integrity(args.book, [session], str(config.get("book_kind", "")))
            if integrity["status"] != "PASS":
                payload = {"session": str(session), "check_status": "SESSION_INCOMPLETE", "session_integrity": integrity}
                print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
                return 2
        payload = build_report(session, args.capital_base_cny)
        # Shadow books deliberately explore broad universes.  Their lot
        # statistics remain visible, but only an ACTIVE sleeve can block the
        # formal operational gate.
        if args.fail_on_lot_too_small and payload.get("active_lot_too_small_count", 0):
            payload["check_status"] = "ACTIVE_LOT_TOO_SMALL"
            print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
            return 2
        active_lot_ratio = float(payload.get("active_lot_too_small_ratio", 0.0) or 0.0)
        if (
            args.max_active_lot_too_small_ratio > 0.0
            and active_lot_ratio > args.max_active_lot_too_small_ratio
        ):
            payload["check_status"] = "ACTIVE_LOT_TOO_SMALL_RATIO"
            payload["max_active_lot_too_small_ratio"] = args.max_active_lot_too_small_ratio
            print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
            return 2
        fill_ratio = payload.get("active_fill_ratio")
        if (args.min_active_fill_ratio > 0 and fill_ratio is not None
                and float(fill_ratio) < args.min_active_fill_ratio):
            payload["check_status"] = "FILL_RATIO_BELOW_THRESHOLD"
            print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
            return 2
        zero_streak = daily_zero_signal_streak(args.book, args.trade_date)
        payload["daily_zero_signal_streak"] = zero_streak
        if args.max_daily_zero_signal_streak > 0 and zero_streak >= args.max_daily_zero_signal_streak:
            payload["check_status"] = "DAILY_ZERO_SIGNAL_STREAK"
            print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
            return 2
    else:
        payload = build_book_status(args.book)
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
