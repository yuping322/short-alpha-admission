from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from short_alpha_admission.review.artifact_names import review_artifact_filename
from short_alpha_admission.plugins.policies import resolve_policy




def validate_manifest(manifest: dict) -> list[str]:
    """Validate manifest completeness for admission-grade.

    Returns list of missing field paths.
    """
    required = [
        "git.sha", "git.dirty",
        "resolved_config.config_sha256",
        "market_data.snapshot_sha256",
        "strategies[*].card_sha256",
        "strategies[*].engineering_status",
        "input_fingerprints",
        "artifacts",
    ]
    missing = []
    for path in required:
        keys = path.split(".")
        value = manifest
        try:
            for key in keys:
                # Handle "strategies[*]" → base_key="strategies", wildcard=True
                wildcard_after = False
                if key.endswith("[*]"):
                    base_key = key[:-3]
                    wildcard_after = True
                else:
                    base_key = key

                if base_key == "*" and isinstance(value, list):
                    value = value[0] if value else None
                elif base_key == "*":
                    value = None
                elif isinstance(value, list):
                    value = value[0].get(base_key) if value else None
                elif isinstance(value, dict):
                    value = value.get(base_key)
                else:
                    value = None

                if wildcard_after and isinstance(value, list):
                    value = value[0] if value else None
                elif wildcard_after:
                    value = None
            if value is None or value == "" or (isinstance(value, (list, dict)) and not value):
                missing.append(path)
        except (KeyError, IndexError, TypeError, AttributeError):
            missing.append(path)
    return missing


def add_evidence_status_to_boards(staging: Path) -> None:
    """Add evidence_status column to all review board CSVs in staging."""
    board_patterns = [
        review_artifact_filename("single_strategy_board"),
        review_artifact_filename("execution_cost_board"),
        review_artifact_filename("period_board"),
        review_artifact_filename("overlap_risk_board"),
        review_artifact_filename("combo_marginal_board"),
        review_artifact_filename("holding_overlap_board"),
        review_artifact_filename("execution_cost_board"),
        review_artifact_filename("style_attribution_board"),
        review_artifact_filename("tradability_board"),
        review_artifact_filename("gate_review_board"),
    ]
    for pattern in board_patterns:
        board_path = staging / pattern
        if not board_path.exists():
            continue
        df = pd.read_csv(board_path)
        if "evidence_status" in df.columns:
            continue
        statuses = []
        for _, row in df.iterrows():
            n_days = row.get("n_days", row.get("n_observations", 0))
            if n_days == 0 or pd.isna(row.get("sharpe", row.get("mean", pd.NA))):
                statuses.append("insufficient_sample")
            elif row.get("admission_decision") == "DataBlocked":
                statuses.append("blocked")
            else:
                statuses.append("ok")
        df["evidence_status"] = statuses
        df.to_csv(board_path, index=False)


def add_regime_history_to_staging(
    staging: Path,
    provider,
    start: str,
    end: str,
    *,
    project_root: Path,
) -> None:
    """Compute and write regime_history.parquet to staging."""
    policy = resolve_policy("regime")
    regime_history = getattr(policy, "regime_history")

    history = regime_history(provider, start, end)
    if not history.empty:
        history.to_parquet(staging / "regime_history.parquet", index=False)


def add_risk_budget_violations(staging: Path, holdings: pd.DataFrame, specs: list) -> None:
    """Write risk_budget_violations.json from holdings and RuntimeSpecs."""
    from short_alpha_admission.execution.risk import validate_risk_budget, write_risk_budget_violations

    if holdings.empty or not specs:
        return

    violations = validate_risk_budget(holdings, specs, None)
    violations_path = staging / "risk_budget_violations.json"
    write_risk_budget_violations(violations, str(violations_path))


def add_gate_review_board(staging: Path, daily: pd.DataFrame, periods: list[dict] | None = None) -> None:
    """Add gate_review_board.csv to staging from daily PnL."""
    from short_alpha_admission.review.gate import gate_board

    # Accept both list[dict] and DataFrame formats
    if periods is not None and isinstance(periods, pd.DataFrame):
        period_list: list | None = None
    else:
        period_list = periods
    gate = gate_board(daily, periods=period_list)
    if not gate.empty:
        gate.to_csv(staging / review_artifact_filename("gate_review_board"), index=False)


def add_alpha_similarity_board(
    staging: Path,
    specs: list,
    daily: pd.DataFrame,
    provider,
    config,
    holdings: pd.DataFrame | None = None,
) -> None:
    """Emit cross-strategy alpha similarity & redundancy board into admission staging."""
    from short_alpha_admission.review.similarity import build_alpha_similarity_board

    sig_path = staging / "signals.parquet"
    strategy_boards = sorted((staging / "strategies").glob("*/signal_board.parquet")) if (staging / "strategies").is_dir() else []
    if sig_path.is_file():
        signals = pd.read_parquet(sig_path)
    elif strategy_boards:
        frames = []
        for board_path in strategy_boards:
            part = pd.read_parquet(board_path)
            keep = [c for c in ("strategy_id", "signal_date", "stock_code", "score") if c in part.columns]
            if {"strategy_id", "signal_date", "stock_code"}.issubset(keep):
                frames.append(part[keep])
        signals = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    elif holdings is not None and not holdings.empty and {"strategy_id", "stock_code"}.issubset(holdings.columns):
        date_col = "signal_date" if "signal_date" in holdings.columns else "trade_date"
        if date_col in holdings.columns:
            signals = holdings[["strategy_id", date_col, "stock_code"]].rename(columns={date_col: "signal_date"})
        else:
            signals = pd.DataFrame()
    else:
        signals = pd.DataFrame()

    if signals.empty and (daily is None or daily.empty):
        return

    bench_series = None
    if provider is not None:
        try:
            from short_alpha_admission.market_data import DataRequest

            bench_id = str(getattr(config, "benchmark_id", None) or "csi1000")
            bench_ds = bench_id if bench_id.startswith("benchmark_") else f"benchmark_{bench_id}"
            bench_df = provider.read(
                bench_ds,
                DataRequest.build(start=getattr(config, "start", None), end=getattr(config, "end", None)),
            )
            if isinstance(bench_df, pd.DataFrame) and not bench_df.empty and "daily_return" in bench_df.columns:
                bench_series = bench_df.sort_values("trade_date").set_index("trade_date")["daily_return"]
        except Exception:
            bench_series = None

    family_map = {
        str(getattr(spec, "strategy_id", "")): str(
            (getattr(spec, "metadata", None) or {}).get("family") or "unclassified"
        )
        for spec in (specs or [])
    }
    board = build_alpha_similarity_board(
        signals,
        daily_returns=daily if daily is not None and not daily.empty else None,
        benchmark_returns=bench_series,
        family_map=family_map,
    )
    if not board.empty:
        board.to_csv(staging / review_artifact_filename("alpha_similarity_board"), index=False)


def integrate_admission_features(
    staging: Path,
    provider,
    config,
    specs: list,
    holdings: pd.DataFrame,
    primary_daily: pd.DataFrame,
    periods,
    project_root: Path,
) -> None:
    """Run all admission-grade feature integrations after the main run loop.

    This is the single entry point for runner post-processing.
    """
    # 1. evidence_status on all boards
    add_evidence_status_to_boards(staging)

    # 2. Gate review board
    add_gate_review_board(staging, primary_daily, periods)

    # 3. regime_history.parquet
    add_regime_history_to_staging(
        staging, provider, config.start, config.end, project_root=project_root,
    )

    # 4. Risk budget violations
    add_risk_budget_violations(staging, holdings, specs)

    # 5. Validate manifest after publish
    manifest_path = staging / "manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        missing = validate_manifest(manifest)
        if missing:
            with open(staging / "manifest_validation.json", "w", encoding="utf-8") as f:
                json.dump({"missing_fields": missing}, f, indent=2)

    # 6. Publish-time assumption evidence (Direction 3: PIT timestamp logging)
    write_data_publish_time_evidence(staging, provider)

    # 7. Evidence enrichment — trial census status
    _write_trial_census_status(staging, specs, provider)

    # 8. Cross-strategy alpha similarity & redundancy board
    add_alpha_similarity_board(staging, specs, primary_daily, provider, config, holdings=holdings)


def write_data_publish_time_evidence(staging: Path, provider) -> dict | None:
    """Verify and write publish-time assumption evidence for all sources.

    For sources with assumed publish times (e.g. ``lhb_detail_summary``),
    this checks if the actual fetch timestamp recorded by the provider
    falls within a reasonable window after market close (15:00-19:00 CST).
    The result is written to ``publish_time_evidence.json`` in staging.
    Only explicit source publication metadata is accepted; local read time is
    not treated as evidence for the PIT policy.

    Returns
    -------
    dict | None
        Verification results keyed by logical source name, or None on error.
    """
    if provider is None:
        return None
    from short_alpha_admission.data.catalog import (
        SourceSnapshot,
        _pit_timestamp_check,
        verify_publish_time_assumption,
    )

    lhb_specs = [
        {"logical_name": "lhb_detail_summary", "known_at": "T_after_close_assumed"},
        {"logical_name": "stock_daily", "known_at": "T_close"},
    ]
    results = {}
    for spec in lhb_specs:
        name = spec["logical_name"]
        issues, actual_ts = _pit_timestamp_check(name, spec["known_at"], provider)
        snapshot = SourceSnapshot(
            logical_name=name, paths=(), file_count=0, byte_count=0,
            date_min=None, date_max=None, fingerprint="",
            status="WARN" if issues else "PASS",
            issues=tuple(issues),
            known_at_policy=spec["known_at"],
            unit_contract=None, actual_fetch_ts=actual_ts,
        )
        results[name] = verify_publish_time_assumption(snapshot)

    evidence_path = staging / "publish_time_evidence.json"
    with open(evidence_path, "w", encoding="utf-8") as f:
        json.dump({
            "schema_version": "publish_time_evidence/1.0",
            "description": (
                "Verification of known_at policy assumptions using provider fetch timestamps. "
                "Sources with T_after_close_assumed are verified if fetched between "
                "market close (15:00 CST) and 19:00 CST."
            ),
            "results": results,
            "summary": {
                "total": len(results),
                "verified": sum(1 for v in results.values() if v.get("verified")),
                "unverified": sum(1 for v in results.values() if not v.get("verified")),
            },
        }, f, indent=2, default=str)
    return results


def _write_trial_census_status(staging: Path, specs: list, provider) -> None:
    """Write per-strategy trial census status to staging.

    Reads the trial_census_status from each strategy's card and writes a
    consolidated CSV. The runner's main loop may have updated this status
    from actual signal data via ``trial_census()``.
    """
    from short_alpha_admission.config.card_loader import load_card
    trial_rows = []
    for spec in specs:
        card = load_card(spec.card_path)
        evidence = card.raw.get("evidence", {})
        trial_rows.append({
            "strategy_id": spec.strategy_id,
            "strategy_version": spec.version,
            "trial_census_status": evidence.get("trial_census_status", "missing"),
            "experiment_family": evidence.get("experiment_family", ""),
            "final_experiment_id": evidence.get("final_experiment_id", ""),
        })
    if trial_rows:
        pd.DataFrame(trial_rows).to_csv(staging / "trial_census_status.csv", index=False)
