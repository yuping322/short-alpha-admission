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
from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.artifacts import write_json
from short_alpha_admission.config import load_config
from short_alpha_admission.registry import resolve_registry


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


def _metadata(strategy_id: str) -> tuple[str, str, str]:
    try:
        spec = resolve_registry(Path(__file__).resolve().parents[1], [strategy_id])[0]
        return spec.role, str(spec.metadata.get("family", strategy_id)), str(spec.metadata.get("evaluation_mode", "portfolio_candidate"))
    except Exception:
        return "Unknown", "unknown", "portfolio_candidate"


def _role_metric(role: str, run_state: str) -> str:
    if run_state == "ACTIVE":
        return "allocated_portfolio_contribution"
    if role == "Overlay":
        return "paired_add_one_uplift_required"
    if role == "Window":
        return "conditional_window_standalone_return"
    return "standalone_return"


def build_candidate_review(output_root: Path, book_prefix: str, profile: Path, trade_date: str, *, destination: Path | None = None) -> Path:
    config = load_config(profile)
    destination = destination or output_root.parent / "candidate-review" / f"trade_date={trade_date}"
    destination.mkdir(parents=True, exist_ok=True)
    rows = []
    for allocation in config.allocations:
        sid = allocation.strategy_id
        book = output_root / f"{book_prefix}_{sid}"
        sessions = sorted((book / "sessions").glob("trade_date=*")) if (book / "sessions").exists() else []
        returns: list[float] = []
        contributions: list[float] = []
        fingerprints: set[str] = set()
        valid_sessions = 0
        for session in sessions:
            try:
                manifest = json.loads((session / "manifest.json").read_text(encoding="utf-8"))
                if manifest.get("status") not in {"COMPLETE", "PARTIAL"}:
                    continue
                valid_sessions += 1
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
        role, family, mode = _metadata(sid)
        rows.append({
            "strategy_id": sid, "run_state": allocation.run_state, "role": role, "family_id": family,
            "evaluation_mode": mode, "session_count": valid_sessions, "return_observations": int(len(array)),
            "mean_return": float(array.mean()) if len(array) else None,
            "volatility": float(array.std(ddof=1)) if len(array) > 1 else None,
            "sharpe_daily": float(array.mean() / array.std(ddof=1) * math.sqrt(252)) if len(array) > 1 and array.std(ddof=1) > 0 else None,
            "portfolio_contribution_observations": int(len(contribution_array)),
            "mean_portfolio_contribution": float(contribution_array.mean()) if len(contribution_array) else None,
            "role_review_metric": _role_metric(role, allocation.run_state),
            "trial_fingerprint_count": len(fingerprints), "p_value": _p_value_mean(array),
        })
    p_values = {str(row["strategy_id"]): row["p_value"] for row in rows}
    q_values = _bh_adjusted(p_values)
    for row in rows:
        row["fdr_q_value"] = q_values[str(row["strategy_id"])]
        # PBO needs enough independent historical folds; never fake it from a
        # two-day candidate run.
        row["pbo_status"] = "READY_FOR_CSCV" if row["return_observations"] >= 40 else "INSUFFICIENT_HISTORY"
    frame = pd.DataFrame(rows)
    frame.to_csv(destination / "candidate_review.csv", index=False)
    effective_trials = int(frame["trial_fingerprint_count"].sum()) if not frame.empty else 0
    write_json(destination / "manifest.json", {
        "schema_version": "candidate_review/1.0", "trade_date": trade_date, "book_prefix": book_prefix,
        "status": "COMPLETE", "strategy_count": len(rows),
        "trial_census": {"configured_trials": len(rows), "effective_selection_trials": effective_trials,
                          "multiple_testing_method": "benjamini_hochberg", "pbo_method": "CSCV_when_ready"},
        "artifacts": {"candidate_review.csv": hashlib.sha256((destination / "candidate_review.csv").read_bytes()).hexdigest()},
    })
    return destination


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--book-prefix", required=True)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--trade-date", required=True)
    parser.add_argument("--destination", type=Path)
    args = parser.parse_args()
    print(build_candidate_review(args.output_root, args.book_prefix, args.profile, args.trade_date, destination=args.destination))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
