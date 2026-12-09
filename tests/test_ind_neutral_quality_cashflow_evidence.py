from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission_extensions.research.candidate_admission_evidence import (
    PRIMARY_SCENARIO,
    STRESS_SCENARIO,
    analyze_admission_run,
    render_evidence_markdown,
    write_evidence_bundle,
)
from short_alpha_admission_extensions.strategies.ind_neutral_quality_cashflow_20d import (
    ADMISSION_PROFILE as IND_NEUTRAL_QCF_ADMISSION_PROFILE,
    OVERLAP_SHADOW_IDS,
    STRATEGY_ID as IND_NEUTRAL_QCF_CANDIDATE_ID,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _synthetic_standalone_daily(
    *,
    candidate_id: str,
    engine_ids: list[str],
    n_days: int = 120,
) -> pd.DataFrame:
    rng = np.random.default_rng(11)
    dates = pd.bdate_range("2025-01-02", periods=n_days)
    rows: list[dict] = []
    bench = rng.normal(0.0002, 0.01, size=n_days)
    for sid in [candidate_id, *engine_ids]:
        noise = rng.normal(0.0003, 0.008, size=n_days)
        blend = 0.15 if sid == candidate_id else 0.0
        base_engine = engine_ids[0]
        if sid not in {candidate_id, base_engine}:
            noise += 0.05 * rng.normal(0.0003, 0.008, size=n_days)
        returns = bench * blend + noise + (0.0004 if sid == candidate_id else 0.0002)
        active = rng.uniform(0.0, 1.0, size=n_days) > 0.2
        for i, dt in enumerate(dates):
            for scenario, cost_tag in (("next_vwap_20bp_2pct", 0.0), ("next_vwap_25bp_2pct", -0.0001)):
                rows.append({
                    "trade_date": dt,
                    "strategy_id": sid,
                    "strategy_version": "v1",
                    "scenario_id": scenario,
                    "net_return": float(returns[i] + (cost_tag if scenario.endswith("25bp_2pct") else 0.0)),
                    "gross_turnover": 0.01 if active[i] else 0.0,
                    "one_way_turnover": 0.005 if active[i] else 0.0,
                    "active_positions": 25.0 if active[i] else 0.0,
                    "benchmark_return": float(bench[i]),
                })
    return pd.DataFrame(rows)


def test_admission_profile_registered() -> None:
    from short_alpha_admission.plugins.configs import run_config

    cfg = run_config(IND_NEUTRAL_QCF_ADMISSION_PROFILE, project_root=PROJECT_ROOT)
    ids = [a.strategy_id for a in cfg.allocations]
    assert IND_NEUTRAL_QCF_CANDIDATE_ID in ids
    live = run_config("live_low_turnover_v1", project_root=PROJECT_ROOT)
    active = {row.strategy_id for row in live.allocations if row.enabled and row.allocation > 0}
    assert set(ids) == {IND_NEUTRAL_QCF_CANDIDATE_ID, *active, *OVERLAP_SHADOW_IDS}
    assert len(active) == 12
    assert sum(1 for a in cfg.allocations if a.allocation == 0) == len(ids)
    assert {item.scenario_id for item in cfg.scenarios} == {PRIMARY_SCENARIO, STRESS_SCENARIO}


def test_analyze_admission_run_gate3_and_overlap(tmp_path: Path) -> None:
    engines = (
        "val_lowvol_liquid_20d_v1",
        "sue_pead_v1",
        "regime_continuous_allocation_v1",
    )
    daily = _synthetic_standalone_daily(candidate_id=IND_NEUTRAL_QCF_CANDIDATE_ID, engine_ids=list(engines))
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    daily.to_parquet(run_dir / "standalone_strategy_daily_pnl.parquet", index=False)

    report = analyze_admission_run(
        run_dir,
        candidate_id=IND_NEUTRAL_QCF_CANDIDATE_ID,
        engine_ids=engines,
    )
    assert report["gate3_residual_dispersion"]["by_engine"]
    assert report["overlap_pair_count"] == len(engines)
    md = render_evidence_markdown(report)
    assert "Gate 3" in md
    assert IND_NEUTRAL_QCF_CANDIDATE_ID in md

    out_dir = tmp_path / "out"
    write_evidence_bundle(report, output_dir=out_dir)
    assert (out_dir / "admission_analysis.json").is_file()
    assert (out_dir / "GATE3_OVERLAP_REPORT.md").is_file()


def test_gate3_blocks_when_a_live_engine_is_missing_from_stress(tmp_path: Path) -> None:
    candidate = IND_NEUTRAL_QCF_CANDIDATE_ID
    engines = ("val_lowvol_liquid_20d_v1", "sue_pead_v1")
    daily = _synthetic_standalone_daily(candidate_id=candidate, engine_ids=list(engines))
    missing = daily["strategy_id"].eq(engines[1]) & daily["scenario_id"].str.contains("25bp")
    daily.loc[~missing].to_parquet(tmp_path / "standalone_strategy_daily_pnl.parquet", index=False)

    report = analyze_admission_run(tmp_path, candidate_id=candidate, engine_ids=engines)
    assert report["gate3_residual_dispersion"]["pass"] is False
    assert engines[1] in report["gate3_residual_dispersion"]["reason"]
    assert report["pure_alpha_gate"]["gates"]["dispersion"] == report["gate3_residual_dispersion"]


def test_evidence_script_replays_both_scenarios_and_analyzes_no_decision(tmp_path, monkeypatch) -> None:
    from scripts import run_ind_neutral_quality_cashflow_evidence as script

    candidate = IND_NEUTRAL_QCF_CANDIDATE_ID
    monkeypatch.setenv("SAA_PROJECT_ROOT", str(PROJECT_ROOT))
    monkeypatch.setenv("SAA_DATA_ROOT", str(tmp_path / "market-data"))
    monkeypatch.setenv("SAA_STATE_ROOT", str(tmp_path))

    def replay(**kwargs):
        assert kwargs["all_scenarios"] is True
        config = kwargs["config"]
        assert {item.scenario_id for item in config.scenarios} == {PRIMARY_SCENARIO, STRESS_SCENARIO}
        assert Path(config.data.root) == tmp_path / "market-data"
        run_dir = kwargs["output_root"] / kwargs["run_id"]
        run_dir.mkdir(parents=True)
        write_path = run_dir / "manifest.json"
        write_path.write_text(json.dumps({
            "preflight_status": "READY",
            "run_status": "SUCCEEDED",
            "review_decision": "NO_DECISION",
        }))
        peers = [row.strategy_id for row in config.allocations if row.strategy_id != candidate]
        daily = _synthetic_standalone_daily(candidate_id=candidate, engine_ids=peers)
        daily.to_parquet(run_dir / "standalone_strategy_daily_pnl.parquet", index=False)
        return run_dir

    monkeypatch.setattr(script, "run_registered", replay)
    output = tmp_path / "evidence"
    assert script.main(["--output", str(output)]) == 0
    report = json.loads((output / "admission_analysis.json").read_text())
    assert len(report["gate3_residual_dispersion"]["by_engine"]) == 12
    assert set(OVERLAP_SHADOW_IDS).issubset(report["overlap"])


def test_overlap_uses_primary_holdings_and_reports_signal_overlap(tmp_path: Path) -> None:
    candidate = IND_NEUTRAL_QCF_CANDIDATE_ID
    peer = "val_lowvol_liquid_20d_v1"
    daily = _synthetic_standalone_daily(candidate_id=candidate, engine_ids=[peer])
    daily.to_parquet(tmp_path / "standalone_strategy_daily_pnl.parquet", index=False)
    date = daily["trade_date"].iloc[0]
    rows = [
        (date, candidate, PRIMARY_SCENARIO, "sh.600001", 1.0),
        (date, peer, PRIMARY_SCENARIO, "sh.600001", 1.0),
        (date, candidate, STRESS_SCENARIO, "sh.600002", 1.0),
        (date, peer, STRESS_SCENARIO, "sh.600003", 1.0),
    ]
    pd.DataFrame(rows, columns=["trade_date", "strategy_id", "scenario_id", "stock_code", "weight"]).to_parquet(
        tmp_path / "standalone_holdings.parquet", index=False,
    )
    for strategy_id in (candidate, peer):
        folder = tmp_path / "strategies" / strategy_id / "standalone" / PRIMARY_SCENARIO
        folder.mkdir(parents=True)
        pd.DataFrame({"signal_date": [date], "stock_code": ["sh.600002"]}).to_parquet(
            folder / "signal_board.parquet", index=False,
        )

    report = analyze_admission_run(tmp_path, candidate_id=candidate, engine_ids=(peer,))
    overlap = report["overlap"][peer]
    assert overlap["mean_position_jaccard"] == 1.0
    assert overlap["signal_jaccard"] == 1.0
