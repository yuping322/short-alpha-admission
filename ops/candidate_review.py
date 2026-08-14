#!/usr/bin/env python3
"""Lightweight nightly longitudinal review for candidate shards.

This is intentionally read-only: it never rebuilds historical signals.  It
uses immutable sessions to maintain a trial census, duplicate-selection count,
family/role metrics and an honest multiple-testing/PBO readiness status.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.artifacts import write_json
from short_alpha_admission.config import load_config
from short_alpha_admission.infrastructure.files import sha256_file
from short_alpha_admission.plugins.registry import resolve_registry


def _p_value_mean(returns: np.ndarray) -> float | None:
    values = returns[np.isfinite(returns)]
    if len(values) < 5:
        return None
    std = float(values.std(ddof=1))
    if std == 0:
        return 1.0 if float(values.mean()) <= 0 else 0.0
    z = float(values.mean()) / (std / math.sqrt(len(values)))
    return float(math.erfc(abs(z) / math.sqrt(2)))


def _bh_adjusted(p_values: dict[str, float | None]) -> dict[str, float | None]:
    valid = sorted((value, sid) for sid, value in p_values.items() if value is not None)
    count = len(valid)
    result = {sid: None for sid in p_values}
    running = 1.0
    for rank, (value, sid) in reversed(list(enumerate(valid, start=1))):
        running = min(running, value * count / rank)
        result[sid] = running
    return result


def _metadata(project_root: Path, strategy_id: str) -> tuple[str, str, str]:
    spec = resolve_registry(project_root, [strategy_id])[0]
    return spec.role, str(spec.metadata.get("family", strategy_id)), str(spec.metadata.get("evaluation_mode", "portfolio_candidate"))


def _role_metric(role: str, run_state: str) -> str:
    if run_state == "ACTIVE":
        return "allocated_portfolio_contribution"
    if role == "Overlay":
        return "paired_add_one_uplift_required"
    if role == "Window":
        return "conditional_window_standalone_return"
    return "standalone_return"


def _session_manifest_hash(session: Path) -> str:
    return sha256_file(session / "manifest.json")


def build_candidate_review(output_root: Path, book_prefix: str, profile: Path, trade_date: str, *, project_root: Path, destination: Path | None = None) -> Path:
    config = load_config(profile, project_root=project_root)
    destination = destination or output_root.parent / "candidate-review" / f"trade_date={trade_date}"
    if destination.exists():
        manifest_path = destination / "manifest.json"
        if manifest_path.exists():
            try:
                existing = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                existing = {}
            if (existing.get("schema_version") == "candidate_review/1.1"
                    and existing.get("trade_date") == trade_date
                    and existing.get("book_prefix") == book_prefix):
                return destination
        # Preserve pre-as-of review artifacts, but do not let their mutable
        # semantics block creation of the corrected immutable revision.
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        archived = destination.parent / ".superseded_candidate_reviews" / f"{destination.name}.{stamp}"
        archived.parent.mkdir(parents=True, exist_ok=True)
        destination.replace(archived)
    staging = destination.with_name(f".{destination.name}.staging")
    if staging.exists():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        orphaned = destination.parent / ".orphaned_candidate_review_staging" / f"{staging.name}.{stamp}"
        orphaned.parent.mkdir(parents=True, exist_ok=True)
        staging.replace(orphaned)
    staging.mkdir(parents=True)
    as_of = pd.Timestamp(trade_date).normalize()
    rows = []
    input_sessions: list[dict[str, str]] = []
    for allocation in config.allocations:
        sid = allocation.strategy_id
        book = output_root / f"{book_prefix}_{sid}"
        sessions = []
        if (book / "sessions").exists():
            for session in (book / "sessions").glob("trade_date=*"):
                session_date = pd.to_datetime(session.name.removeprefix("trade_date="), errors="coerce")
                if pd.notna(session_date) and pd.Timestamp(session_date).normalize() <= as_of:
                    sessions.append(session)
            sessions.sort()
        returns: list[float] = []
        contributions: list[float] = []
        fingerprints: set[str] = set()
        valid_sessions = 0
        for session in sessions:
            try:
                manifest = json.loads((session / "manifest.json").read_text(encoding="utf-8"))
                manifest_date = pd.to_datetime(str(manifest.get("trade_date", ""))[:10], errors="coerce")
                session_date = pd.to_datetime(session.name.removeprefix("trade_date="), errors="coerce")
                if (manifest.get("status") != "COMPLETE" or pd.isna(manifest_date)
                        or pd.Timestamp(manifest_date).normalize() != pd.Timestamp(session_date).normalize()):
                    continue
                valid_sessions += 1
                input_sessions.append({
                    "strategy_id": sid,
                    "trade_date": session.name.removeprefix("trade_date="),
                    "manifest_sha256": _session_manifest_hash(session),
                })
            except (OSError, json.JSONDecodeError):
                continue
            pnl_path = session / "daily_pnl.parquet"
            if pnl_path.exists():
                pnl = pd.read_parquet(pnl_path)
                if "net_return" in pnl:
                    returns.extend(pd.to_numeric(pnl["net_return"], errors="coerce").dropna().tolist())
                if "portfolio_contribution" in pnl:
                    contributions.extend(pd.to_numeric(pnl["portfolio_contribution"], errors="coerce").dropna().tolist())
            # Factor-research strategies deliberately do not emit executable
            # signals; their selection lineage lives in research_signals.
            signal_path = session / "research_signals.parquet"
            if not signal_path.exists():
                signal_path = session / "signals.parquet"
            if signal_path.exists():
                signals = pd.read_parquet(signal_path)
                if not signals.empty and "stock_code" in signals:
                    columns = [column for column in ["stock_code", "target_weight"] if column in signals]
                    fingerprint = signals[columns].sort_values("stock_code").to_csv(index=False, float_format="%.12g")
                    fingerprints.add(hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()[:20])
        array = np.asarray(returns, dtype=float)
        contribution_array = np.asarray(contributions, dtype=float)
        role, family, mode = _metadata(project_root, sid)
        metric_array = contribution_array if allocation.run_state == "ACTIVE" and len(contribution_array) else array
        metric_basis = "portfolio_contribution" if allocation.run_state == "ACTIVE" and len(contribution_array) else "standalone_return"
        # Overlay promotion requires a paired add-one portfolio comparison.
        # This daily shard review does not have that counterfactual, so it may
        # never manufacture a P-value or a promotion-ready PBO label.
        p_value = None if role == "Overlay" else _p_value_mean(metric_array)
        rows.append({
            "strategy_id": sid, "run_state": allocation.run_state, "role": role, "family_id": family,
            "evaluation_mode": mode, "session_count": valid_sessions, "return_observations": int(len(array)),
            "mean_return": float(array.mean()) if len(array) else None,
            "volatility": float(array.std(ddof=1)) if len(array) > 1 else None,
            "sharpe_daily": float(array.mean() / array.std(ddof=1) * math.sqrt(252)) if len(array) > 1 and array.std(ddof=1) > 0 else None,
            "portfolio_contribution_observations": int(len(contribution_array)),
            "mean_portfolio_contribution": float(contribution_array.mean()) if len(contribution_array) else None,
            "role_review_metric": _role_metric(role, allocation.run_state),
            "statistical_return_basis": metric_basis,
            "selection_fingerprint_count": len(fingerprints), "p_value": p_value,
        })
    p_values = {str(row["strategy_id"]): row["p_value"] for row in rows}
    q_values = _bh_adjusted(p_values)
    for row in rows:
        row["fdr_q_value"] = q_values[str(row["strategy_id"])]
        row["pbo_status"] = "REQUIRES_CSCV_TRIAL_RETURNS"
        row["review_status"] = "REQUIRES_PAIRED_ADD_ONE" if row["role"] == "Overlay" else "EXPLORATORY"
    frame = pd.DataFrame(rows)
    frame.to_csv(staging / "candidate_review.csv", index=False)
    selection_fingerprints = int(frame["selection_fingerprint_count"].sum()) if not frame.empty else 0
    write_json(staging / "manifest.json", {
        "schema_version": "candidate_review/1.1", "trade_date": trade_date, "book_prefix": book_prefix,
        "status": "COMPLETE", "strategy_count": len(rows),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "input_sessions": sorted(input_sessions, key=lambda item: (item["trade_date"], item["strategy_id"])),
        "trial_census": {"configured_strategies": len(rows), "selection_fingerprint_count": selection_fingerprints,
                          "trial_census_status": "EXTERNAL_RESEARCH_CENSUS_REQUIRED",
                          "multiple_testing_method": "benjamini_hochberg_exploratory",
                          "pbo_method": "CSCV_TRIAL_RETURNS_REQUIRED"},
        "artifacts": {"candidate_review.csv": sha256_file(staging / "candidate_review.csv")},
    })
    staging.replace(destination)
    return destination


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--book-prefix", required=True)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--trade-date", required=True)
    parser.add_argument("--destination", type=Path)
    parser.add_argument("--project-root", type=Path, required=True)
    args = parser.parse_args()
    print(build_candidate_review(args.output_root, args.book_prefix, args.profile, args.trade_date, project_root=args.project_root, destination=args.destination))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
