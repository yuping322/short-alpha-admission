from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from short_alpha_admission.config.runtime import StyleBucketLimit
from short_alpha_admission.contracts.fpe_context import export_strategy_runtime_context
from short_alpha_admission.contracts.portfolio_release import load_portfolio_release
from short_alpha_admission.execution.risk import project_account_intents


def test_export_strategy_runtime_context_from_regime_and_activation(tmp_path: Path) -> None:
    regime_path = tmp_path / "regime_snapshot.json"
    regime_path.write_text(
        json.dumps({"status": "RECESSION", "confidence": 0.8}), encoding="utf-8"
    )
    plan_path = tmp_path / "activation_candidate_plan.csv"
    pd.DataFrame([
        {
            "trade_date": "2026-09-02",
            "strategy_id": "micro_a",
            "enabled": True,
            "weight_multiplier": 0.5,
            "reason_codes": "REGIME_REDUCED",
        },
        {
            "trade_date": "2026-09-02",
            "strategy_id": "micro_b",
            "enabled": False,
            "weight_multiplier": 0.5,
            "reason_codes": "REGIME_FORBIDDEN",
        },
        {
            "trade_date": "2026-09-02",
            "strategy_id": "core_c",
            "enabled": True,
            "weight_multiplier": 1.0,
            "reason_codes": "",
        },
    ]).to_csv(plan_path, index=False)

    out_path = tmp_path / "strategy_runtime_context.yaml"
    payload = export_strategy_runtime_context(
        strategy_ids=["micro_a", "micro_b", "core_c"],
        as_of="2026-09-02T15:00:00+08:00",
        known_at="2026-09-02T17:00:00+08:00",
        valid_until="2026-09-04T15:00:00+08:00",
        regime_snapshot=regime_path,
        activation_plan=plan_path,
        degradation_scores={"micro_a": 0.2, "core_c": 0.0},
        output_path=out_path,
    )
    assert out_path.is_file()
    assert payload["schema_version"] == "strategy_runtime_context/1.0"
    assert payload["market_regime"] == {"regime_id": "RECESSION", "confidence": 0.8}
    by_id = {row["strategy_id"]: row for row in payload["strategies"]}
    assert by_id["micro_a"]["regime_multiplier"] == pytest.approx(0.5)
    assert by_id["micro_a"]["degradation_score"] == pytest.approx(0.2)
    assert "DEGRADATION_REDUCED" in by_id["micro_a"]["reason_codes"]
    assert by_id["micro_b"]["regime_multiplier"] == pytest.approx(0.0)
    assert "ACTIVATION_DISABLED" in by_id["micro_b"]["reason_codes"]
    assert by_id["core_c"]["regime_multiplier"] == pytest.approx(1.0)


def test_export_strategy_runtime_context_fails_closed_on_bad_inputs() -> None:
    with pytest.raises(ValueError, match="missing/NaN"):
        export_strategy_runtime_context(
            strategy_ids=["micro_a"],
            as_of="2026-09-02T15:00:00+08:00",
            known_at="2026-09-02T17:00:00+08:00",
            activation_plan=pd.DataFrame([
                {"strategy_id": "micro_a", "enabled": float("nan"), "weight_multiplier": 0.5}
            ]),
        )
    with pytest.raises(ValueError, match="unknown strategy_id"):
        export_strategy_runtime_context(
            strategy_ids=["micro_a"],
            as_of="2026-09-02T15:00:00+08:00",
            known_at="2026-09-02T17:00:00+08:00",
            degradation_scores={"typo_strategy": 1.0},
        )



def test_scheme_a_end_to_end_saa_to_fpe_to_saa_style_projection(tmp_path: Path) -> None:
    """Phase 3 cross-repo integration: SAA exports strategy_runtime_context ->
    FPE optimizes STRATEGY_BUDGET with regime/degradation/style-group caps and
    verifies deterministic replay -> SAA loads portfolio_release.json and runs
    pre-trade style-bucket projection with utilization telemetry."""
    fpe = pytest.importorskip("fpe")
    engine = fpe.PortfolioEngine()

    bundle = tmp_path / "saa_run"
    bundle.mkdir()
    dates = pd.bdate_range("2026-07-01", periods=45)
    rng = np.random.default_rng(23)
    defs = {"micro_a": 0.0022, "micro_b": 0.0019, "core_c": 0.0014}
    rows = []
    for sid, drift in defs.items():
        for dt, val in zip(dates, drift + rng.normal(0.0, 0.0004, len(dates))):
            rows.append({
                "strategy_id": sid,
                "strategy_version": "v1",
                "scenario_id": "next_vwap_15bp_2pct",
                "trade_date": dt,
                "known_at": pd.Timestamp("2026-09-02T17:00:00Z"),
                "net_return": float(val),
            })
    pd.DataFrame(rows).to_parquet(bundle / "standalone_strategy_daily_pnl.parquet", index=False)
    (bundle / "runtime_specs.json").write_text(
        json.dumps({
            "schema_version": "runtime_specs/1.0",
            "specs": {
                sid: {
                    "strategy_version": "v1",
                    "family_id": f"fam_{sid}",
                    "max_portfolio_weight": 0.35,
                    "card_sha256": f"card-{sid}",
                }
                for sid in defs
            },
        }),
        encoding="utf-8",
    )
    (bundle / "manifest.json").write_text(json.dumps({"schema_version": "short_alpha_run_manifest/1.0"}), encoding="utf-8")

    (tmp_path / "base_profile.yaml").write_text(
        yaml.safe_dump({
            "schema_version": "admission_config/1.1",
            "mode": "paper_daily",
            "data": {"provider": "local_tushare", "root": "data", "strict": True},
            "run": {"run_id": "base", "start": "2021-01-01", "end": "2026-08-31"},
            "strategies": [
                {"strategy_id": sid, "version": "v1", "allocation": 0.15, "run_state": "PAPER"}
                for sid in defs
            ],
            "periods": {
                "research": ["2021-01-01", "2022-12-31"],
                "validation": ["2023-01-01", "2024-06-30"],
                "lockbox": ["2024-07-01", "2026-08-31"],
            },
            "evaluation": {"sleeve_mode": "portfolio", "benchmark": "csi1000"},
            "execution": {
                "default_entry": "next_vwap",
                "scenarios": ["next_vwap"],
                "one_way_costs": [0.0015],
                "primary_scenario": "next_vwap_15bp_2pct",
                "participation_rate": 0.02,
                "min_amount_cny": 20000000,
                "max_open_gap": 0.07,
            },
            "portfolio": {"capital_base_cny": 10000000},
            "outputs": {"root": "runs", "fingerprint_inputs": True},
        }, sort_keys=False),
        encoding="utf-8",
    )
    (tmp_path / "roles.yaml").write_text(
        yaml.safe_dump({
            "schema_version": "role_evidence_set/1.0",
            "known_at": "2026-09-02T17:00:00Z",
            "strategies": [
                {
                    "strategy_id": sid,
                    "eligibility_state": "ELIGIBLE",
                    "intended_functions": ["RETURN"],
                    "qualified_functions": ["RETURN"],
                    "implementation_form": "STANDALONE",
                    "evidence_id": f"ev-{sid}",
                    "logic_status": "PASS",
                    "empirical_status": "PASS",
                    "style_groups": ["MICRO_CAP"] if sid.startswith("micro_") else ["CORE"],
                }
                for sid in defs
            ],
        }, sort_keys=False),
        encoding="utf-8",
    )
    (tmp_path / "policy.yaml").write_text(
        yaml.safe_dump({
            "schema_version": "portfolio_policy/1.0",
            "decision_level": "STRATEGY_BUDGET",
            "regime_scaling_enabled": True,
            "dynamic_feedback_enabled": True,
            "objective": {
                "risk_aversion": 4.0,
                "tail_aversion": 0.5,
                "uncertainty_penalty": 0.5,
                "covariance_shrinkage": 0.25,
                "cvar_alpha": 0.95,
            },
            "constraints": {
                "min_cash": 0.20,
                "max_total_allocation": 0.80,
                "default_max_strategy_weight": 0.35,
                "style_group_max_allocations": {"MICRO_CAP": 0.25},
            },
        }, sort_keys=False),
        encoding="utf-8",
    )

    # 1. SAA exports strategy_runtime_context.yaml
    ctx_path = tmp_path / "strategy_runtime_context.yaml"
    export_strategy_runtime_context(
        strategy_ids=list(defs),
        as_of="2026-09-02T15:00:00+08:00",
        known_at="2026-09-02T17:00:00+08:00",
        valid_until="2026-09-05T15:00:00+08:00",
        regime_snapshot={"status": "NEUTRAL_ROTATION", "confidence": 0.75},
        activation_plan=pd.DataFrame([
            {"strategy_id": "micro_a", "enabled": True, "weight_multiplier": 0.8},
            {"strategy_id": "micro_b", "enabled": True, "weight_multiplier": 0.5},
            {"strategy_id": "core_c", "enabled": True, "weight_multiplier": 1.0},
        ]),
        degradation_scores={"micro_a": 0.0, "micro_b": 0.5, "core_c": 0.0},
        output_path=ctx_path,
    )

    # 2. FPE runs STRATEGY_BUDGET + deterministic replay
    spec_path = tmp_path / "run_spec.yaml"
    spec_path.write_text(
        yaml.safe_dump({
            "schema_version": "run_spec/2.0",
            "run_id": "scheme_a_bridge",
            "decision_at": "2026-09-03T08:00:00Z",
            "known_at_cutoff": "2026-09-03T08:00:00Z",
            "valid_from": "2026-09-03",
            "decision_level": "STRATEGY_BUDGET",
            "seed": 42,
            "publish_root": "runs",
            "policy": "policy.yaml",
            "inputs": [
                {
                    "name": "strategy_returns",
                    "kind": "STRATEGY_RETURNS_BUNDLE",
                    "provider": "fpe.providers.strategy.short_alpha_bundle",
                    "paths": {
                        "bundle": "saa_run",
                        "role_evidence": "roles.yaml",
                        "base_profile": "base_profile.yaml",
                    },
                },
                {
                    "name": "strategy_runtime_context",
                    "kind": "STRATEGY_RUNTIME_CONTEXT",
                    "provider": "fpe.providers.strategy.runtime_context",
                    "path": "strategy_runtime_context.yaml",
                },
            ],
        }, sort_keys=False),
        encoding="utf-8",
    )
    fpe_result = engine.optimize(spec_path)
    assert fpe_result.status == "OPTIMAL"
    assert fpe_result.run_path is not None
    assert engine.replay("scheme_a_bridge", tmp_path / "runs")["status"] == "MATCH"

    # 3. SAA loads FPE portfolio_release.json (fail-closed)
    release = load_portfolio_release(
        fpe_result.run_path / "output" / "portfolio_release.json",
        as_of="2026-09-03",
    )
    allocs = {row["strategy_id"]: float(row["allocation"]) for row in release.allocations if row["selected"]}
    assert allocs.get("micro_a", 0.0) + allocs.get("micro_b", 0.0) <= 0.25 + 1e-6
    assert allocs.get("micro_b", 0.0) <= 0.35 * 0.5 * 0.5 + 1e-6

    # 4. On a new day, even if core_c unexpectedly picks a micro-cap stock,
    #    SAA's pre-trade style-bucket projection still enforces the 0.25 hard cap!
    daily_signals = pd.DataFrame([
        {
            "strategy_id": "micro_a",
            "stock_code": "000001.SZ",
            "signal_date": "2026-09-03",
            "target_weight": 1.0,
            "industry": "tech",
            "circ_mv_cny": 2.0e9,
        },
        {
            "strategy_id": "core_c",
            "stock_code": "000002.SZ",
            "signal_date": "2026-09-03",
            "target_weight": 1.0,
            "industry": "consumer",
            "circ_mv_cny": 2.5e9,  # Unexpectedly picked a micro-cap stock!
        },
    ])
    active_signals = daily_signals[daily_signals["strategy_id"].isin(allocs)].copy()
    projected, summary = project_account_intents(
        active_signals,
        allocs,
        max_total_weight=0.80,
        max_single_name_weight=0.35,
        max_industry_weight=0.40,
        style_bucket_limits=(
            StyleBucketLimit("micro_cap", "circ_mv_cny", "lte", 3.0e9, 0.25),
        ),
    )
    micro_total = projected.loc[projected["circ_mv_cny"] <= 3.0e9, "feasible_portfolio_weight"].sum()
    assert micro_total <= 0.25 + 1e-9
    assert summary.loc[0, "style_bucket_breach_count"] == 1
    assert summary.loc[0, "style_clipped_weight"] > 0.0
    assert 0.0 < summary.loc[0, "utilization_ratio"] < 1.0
