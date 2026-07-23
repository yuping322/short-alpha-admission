#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import timedelta
from pathlib import Path

import pandas as pd

PROJECT = Path(__file__).resolve().parents[1]
ROOT = PROJECT
SRC = PROJECT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from short_alpha_admission.artifacts import source_tree_hash
from short_alpha_admission.cascade_features import compute_cascade_features
from short_alpha_admission.cascade_model import CascadeModelError, load_cascade_model
from short_alpha_admission.config import load_config
from short_alpha_admission.market_data import local_provider_from_config
from short_alpha_admission.market_data.contracts import DataRequest
from short_alpha_admission.paths import canonical_output_root
from short_alpha_admission.regime import market_snapshot
from short_alpha_admission.review_gate import research_activation_plan


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_prices(provider, as_of: str) -> pd.DataFrame:
    codes = provider.universe("csi1000", as_of=as_of)
    start = (pd.Timestamp(as_of) - timedelta(days=180)).strftime("%Y-%m-%d")
    request = DataRequest.build(start=start, end=as_of, stock_codes=codes or None)
    prices = provider.read("stock_daily", request)
    limits = provider.read("stk_limit", request)
    if prices.empty:
        raise RuntimeError(f"stock_daily has no rows through {as_of}")
    prices["trade_date"] = pd.to_datetime(prices["trade_date"])
    if not limits.empty:
        limits = limits.copy()
        limits["trade_date"] = pd.to_datetime(limits["trade_date"])
        prices = prices.merge(
            limits[["stock_code", "trade_date", "up_limit", "down_limit"]],
            on=["stock_code", "trade_date"], how="left",
        )
    return prices


def _coverage_health(universe_count: int, price_codes: int, limit_codes: int) -> tuple[str, dict[str, float | int]]:
    """Classify whether a T-day regime snapshot has enough inputs."""
    price_coverage = price_codes / universe_count if universe_count else 0.0
    limit_coverage = limit_codes / universe_count if universe_count else 0.0
    if price_coverage < 0.80:
        status = "BLOCK"
    elif price_coverage < 0.95 or limit_coverage < 0.80:
        status = "WARN"
    else:
        status = "PASS"
    return status, {
        "universe_count": universe_count,
        "stock_daily_codes": price_codes,
        "stk_limit_codes": limit_codes,
        "stock_daily_coverage": price_coverage,
        "stk_limit_coverage": limit_coverage,
    }


def _trailing_continuity_health(provider, prices: pd.DataFrame, as_of: str, lookback_sessions: int = 21) -> tuple[str, dict[str, object]]:
    """Fail closed when return windows bridge missing exchange sessions.

    A current-day coverage check cannot detect a stale historical panel.  The
    regime and several strategies compute 5/20-day returns from ``close``, so
    every exchange session in that trailing window must be represented before
    those returns are trusted.
    """
    start = (pd.Timestamp(as_of) - timedelta(days=45)).strftime("%Y-%m-%d")
    calendar = provider.read("trade_calendar", DataRequest.build(start=start, end=as_of))
    if calendar.empty or "trade_date" not in calendar or "is_open" not in calendar:
        return "BLOCK", {"reason": "trade_calendar_missing_for_continuity", "missing_trade_dates": []}
    open_dates = pd.to_datetime(calendar.loc[pd.to_numeric(calendar["is_open"], errors="coerce").eq(1), "trade_date"], errors="coerce")
    expected = sorted(open_dates.dropna().drop_duplicates().tolist())[-lookback_sessions:]
    observed = set(pd.to_datetime(prices["trade_date"], errors="coerce").dropna().tolist())
    missing = [day.strftime("%Y-%m-%d") for day in expected if day not in observed]
    return ("PASS" if not missing else "BLOCK"), {
        "expected_session_count": len(expected),
        "observed_session_count": len(observed),
        "missing_trade_dates": missing,
    }


def _cascade_research_snapshot(provider, trade_date: str, cascade_config: Path) -> dict[str, object]:
    """Compute a Cascade P(TD)/P(TU) research snapshot -- OBSERVE_ONLY.

    This is a research channel per DEVELOPMENT_PLAN_BATCH2_20260720.md
    Phase 4: it never feeds ``live_activation_allowed``, ``regime_status``,
    or ``recommended_action``. It fails closed if the configured artifact
    is not ``status=FROZEN`` (the shipped ``cascade_lr_v1.json`` is a
    placeholder and will be rejected by design -- see cascade_model.py).
    """
    model = load_cascade_model(cascade_config, require_frozen=True)
    lookback_start = (pd.Timestamp(trade_date) - timedelta(days=400)).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=trade_date)
    benchmark = provider.read("benchmark_csi1000", request)
    if benchmark.empty:
        raise RuntimeError("benchmark_csi1000 has no rows for the Cascade research window")
    benchmark = benchmark.copy()
    benchmark["trade_date"] = pd.to_datetime(benchmark["trade_date"])
    features = compute_cascade_features(benchmark)
    scored = model.score(features)
    scored["trade_date"] = pd.to_datetime(scored["trade_date"])
    row = scored[scored["trade_date"].eq(pd.Timestamp(trade_date))]
    if row.empty:
        raise RuntimeError(f"Cascade features incomplete through {trade_date} (insufficient trailing history)")
    return {
        "schema_version": "cascade_research/1.0",
        "trade_date": trade_date,
        "application_mode": "OBSERVE_ONLY",
        "note": "Research signal only. Does not affect regime_status, recommended_action, or live_activation_allowed.",
        "model_status": model.status,
        "model_source_commit": model.source_commit,
        "model_training_window": list(model.training_window) if model.training_window else None,
        "p_td": float(row["p_td"].iloc[0]),
        "p_tu": float(row["p_tu"].iloc[0]),
    }


def run_check(
    trade_date: str, profile_path: Path, policy_path: Path, output_dir: Path | None = None,
    cascade_config: Path | None = None,
) -> Path:
    config = load_config(profile_path.resolve())
    provider = local_provider_from_config(ROOT, PROJECT, config.data)
    prices = _read_prices(provider, trade_date)
    available_date = pd.Timestamp(prices["trade_date"].max()).strftime("%Y-%m-%d")
    if available_date != trade_date:
        raise RuntimeError(f"requested {trade_date}, latest stock_daily is {available_date}")
    latest_prices = prices[prices["trade_date"].eq(pd.Timestamp(trade_date))]
    universe_count = len(provider.universe("csi1000", as_of=trade_date) or [])
    price_codes = int(latest_prices["stock_code"].nunique()) if not latest_prices.empty else 0
    limit_codes = 0
    if {"up_limit", "down_limit"}.issubset(prices.columns):
        limit_codes = int(latest_prices.dropna(subset=["up_limit", "down_limit"])["stock_code"].nunique())
    health_status, source_coverage = _coverage_health(universe_count, price_codes, limit_codes)
    continuity_status, continuity = _trailing_continuity_health(provider, prices, trade_date)
    if continuity_status == "BLOCK":
        health_status = "BLOCK"
    snapshot = market_snapshot(prices, trade_date)
    snapshot["health_status"] = health_status
    snapshot["source_coverage"] = source_coverage
    snapshot["trailing_continuity"] = continuity
    versions = {item.strategy_id: str(item.version or "") for item in config.allocations if item.is_runnable}
    regime = pd.DataFrame([{"trade_date": pd.Timestamp(trade_date), "status": snapshot.get("status", "UNKNOWN")}])
    plan = research_activation_plan(regime, versions, policy_path.resolve())
    plan["recommended_action"] = plan["regime_status"].map({
        "STRESS": "PAUSE",
        "RISK_ON_DIFFUSION": "CANDIDATE",
    }).fillna("WATCH")
    plan["live_activation_status"] = "BLOCKED_PENDING_ADMISSION_AND_PRODUCTION_ELIGIBILITY"

    data_snapshot = provider.snapshot()
    snapshot["input_fingerprints"] = [data_snapshot.get("snapshot_sha256")]
    snapshot["known_at"] = f"{trade_date}T18:00:00+08:00"
    output = (output_dir or canonical_output_root(PROJECT) / "regime_checks" / f"trade_date={trade_date}").resolve()
    output.mkdir(parents=True, exist_ok=True)
    (output / "regime_snapshot.json").write_text(json.dumps(snapshot, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    plan.to_csv(output / "activation_candidate_plan.csv", index=False)

    cascade_status = "SKIPPED_NO_CONFIG"
    if cascade_config is not None:
        try:
            cascade_snapshot = _cascade_research_snapshot(provider, trade_date, cascade_config)
            (output / "cascade_research.json").write_text(
                json.dumps(cascade_snapshot, indent=2, ensure_ascii=False), encoding="utf-8",
            )
            cascade_status = "COMPUTED"
        except CascadeModelError as exc:
            cascade_status = f"SKIPPED_MODEL_NOT_FROZEN:{exc}"

    payload = {
        "schema_version": "regime_check/1.0",
        "trade_date": trade_date,
        "status": health_status,
        "health_status": health_status,
        "source_coverage": snapshot["source_coverage"],
        "profile_path": str(profile_path.resolve()),
        "profile_sha256": _sha256(profile_path.resolve()),
        "policy_path": str(policy_path.resolve()),
        "policy_sha256": _sha256(policy_path.resolve()),
        "runtime_source_sha256": source_tree_hash(PROJECT / "src"),
        "data_snapshot_sha256": data_snapshot.get("snapshot_sha256"),
        "regime_status": snapshot.get("status"),
        "live_activation_allowed": False,
        "cascade_research_status": cascade_status,
        "artifacts": {},
    }
    artifact_files = [output / "regime_snapshot.json", output / "activation_candidate_plan.csv"]
    if (output / "cascade_research.json").exists():
        artifact_files.append(output / "cascade_research.json")
    for file in artifact_files:
        payload["artifacts"][file.name] = _sha256(file)
    (output / "manifest.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate a T-day market regime and research activation candidate plan")
    parser.add_argument("--trade-date", required=True)
    parser.add_argument("--profile", default=str(PROJECT / "config" / "strategy_profiles" / "forward_paper_daily_v7.yaml"))
    parser.add_argument("--policy", default=str(PROJECT / "config" / "regime" / "activation_policy.forward_holdout_v1.yaml"))
    parser.add_argument("--output-dir")
    parser.add_argument(
        "--cascade-config",
        help="Optional path to a Cascade regime-transition model artifact (research channel, "
             "OBSERVE_ONLY; see DEVELOPMENT_PLAN_BATCH2_20260720.md Phase 4). Omit to skip entirely.",
    )
    args = parser.parse_args()
    output = run_check(
        args.trade_date, Path(args.profile), Path(args.policy),
        Path(args.output_dir) if args.output_dir else None,
        cascade_config=Path(args.cascade_config) if args.cascade_config else None,
    )
    print(output)
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    return 2 if manifest.get("status") == "BLOCK" else 0


if __name__ == "__main__":
    raise SystemExit(main())
