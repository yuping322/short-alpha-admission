from __future__ import annotations

import json

import pandas as pd
import pytest

from short_alpha_admission.infrastructure.files import sha256_file
from short_alpha_admission.paper.evidence import (
    FORWARD_CONTEXT_ARTIFACTS,
    SESSION_ARTIFACTS,
)
from short_alpha_admission.review.longitudinal import _complete_forward_session_days, build_longitudinal_review
from short_alpha_admission.review.health import health_check_board
from short_alpha_admission.review.gate import (
    activation_gate_board,
    forward_gate_board,
    forward_gate_evidence_status_board,
    gate_evidence_status_board,
    research_activation_plan,
)
from short_alpha_admission.review.lhb import lhb_horizon_diagnosis_board
from short_alpha_admission.config import PeriodSpec


def _seal_forward_session(session, payload: dict) -> None:
    for name in (*SESSION_ARTIFACTS, *FORWARD_CONTEXT_ARTIFACTS):
        path = session / name
        if path.exists():
            continue
        if name == "regime_check_manifest.json":
            path.write_text(json.dumps({"status": "PASS"}), encoding="utf-8")
        else:
            path.write_bytes(name.encode())
    payload["artifacts"] = {
        name: sha256_file(session / name)
        for name in (*SESSION_ARTIFACTS, *FORWARD_CONTEXT_ARTIFACTS)
    }
    (session / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")


def _write_run(root, run_id: str, value: float) -> None:
    root.mkdir(parents=True)
    manifest = {
        "run_id": run_id,
        "start": "2021-01-01",
        "end": "2026-01-01",
        "primary_scenario": "next_vwap_15bp_2pct",
        "periods": {"research": ["2021-01-01", "2022-12-31"], "validation": ["2023-01-01", "2024-12-31"], "lockbox": ["2025-01-01", "2026-12-31"]},
    }
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    dates = pd.date_range("2025-01-01", periods=2, freq="D")
    daily = pd.DataFrame({
        "strategy_id": "test_strategy", "strategy_version": "v1", "scenario_id": "next_vwap_15bp_2pct",
        "trade_date": dates, "net_return": [value, value], "gross_return": [value, value],
        "capital_usage": [0.5, 0.5], "active_positions": [2, 2],
    })
    daily.to_parquet(root / "all_strategy_daily_pnl.parquet", index=False)
    pd.DataFrame({"strategy_id": "test_strategy", "trade_date": dates, "net_return": [value, value]}).to_parquet(root / "regime_history.parquet", index=False)
    pd.DataFrame({"trade_date": dates, "strategy_id": "test_strategy", "weight_multiplier": [1.0, 0.0], "regime_status": ["RISK_ON_DIFFUSION", "STRESS"], "enabled": [True, False]}).to_csv(root / "activation_plan_daily.csv", index=False)
    _seal_run(root)


def _seal_run(root) -> None:
    manifest_path = root / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["artifacts"] = {
        str(path.relative_to(root)): sha256_file(path)
        for path in root.rglob("*")
        if path.is_file() and path.name != "manifest.json"
    }
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")


def test_longitudinal_review_keeps_conflict_and_health_evidence(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    _write_run(first, "first", 0.01)
    _write_run(second, "second", 0.02)
    output = build_longitudinal_review([first, second], tmp_path / "out")
    assert (output / "longitudinal_conflicts.csv").exists()
    assert len(pd.read_csv(output / "longitudinal_conflicts.csv")) > 0
    assert not pd.read_csv(output / "review_health_check_board.csv").empty
    assert not pd.read_csv(output / "review_activation_gate_board.csv").empty
    payload = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert payload["daily_conflict_count"] > 0


def test_health_execution_metrics_are_segment_specific():
    dates = pd.to_datetime(["2025-01-02", "2025-01-03", "2026-01-02"])
    daily = pd.DataFrame({
        "strategy_id": ["s"] * 3,
        "strategy_version": ["v1"] * 3,
        "trade_date": dates,
        "net_return": [0.01, 0.01, -0.01],
        "active_positions": [1, 1, 1],
        "capital_usage": [0.1, 0.1, 0.1],
    })
    executions = pd.DataFrame({
        "strategy_id": ["s", "s", "s"],
        "entry_date": dates,
        "trade_date": dates - pd.Timedelta(days=1),
        "trade_date_x": dates - pd.Timedelta(days=2),
        "status": ["FILLED", "BLOCKED", "FILLED"],
        "can_enter": [True, False, True],
        "fill_ratio": [1.0, 0.0, 0.5],
        "open_gap": [0.01, 0.02, 0.03],
    })
    regime = pd.DataFrame({"trade_date": dates, "status": ["RISK_ON", "RISK_ON", "STRESS"]})
    board = health_check_board(
        daily,
        executions=executions,
        regime_history=regime,
        periods=PeriodSpec(research=("2025-01-01", "2025-12-31"), validation=("2026-01-01", "2026-12-31"), lockbox=("2027-01-01", "2027-12-31")),
    )
    year_2025 = board[(board.segment_type == "year") & (board.segment_value == "2025")].iloc[0]
    year_2026 = board[(board.segment_type == "year") & (board.segment_value == "2026")].iloc[0]
    assert year_2025.signal_count == 2
    assert year_2026.signal_count == 1
    assert year_2025.tradable_signal_rate == 0.5
    assert year_2026.tradable_signal_rate == 1.0
    risk_on = board[(board.segment_type == "regime") & (board.segment_value == "RISK_ON")].iloc[0]
    assert risk_on.signal_count == 2
    assert risk_on.tradable_signal_rate == 0.5


def test_activation_gate_reports_same_day_counterfactual():
    dates = pd.date_range("2025-01-01", periods=3, freq="D")
    daily = pd.DataFrame({"strategy_id": "s", "trade_date": dates, "net_return": [0.01, -0.02, 0.01]})
    activation = pd.DataFrame({
        "strategy_id": "s", "trade_date": dates,
        "weight_multiplier": [1.0, 0.0, 0.5],
        "regime_status": ["RISK_ON"] * 3,
        "enabled": [True, False, True],
    })
    board = activation_gate_board(daily, activation)
    row = board.iloc[0]
    assert row.counterfactual_status == "same_days_neutral_vs_policy"
    assert row.neutral_total_return != row.policy_total_return
    assert "policy_minus_neutral_ann" in board.columns


def test_research_activation_plan_is_explicitly_counterfactual(tmp_path):
    policy = tmp_path / "policy.yaml"
    policy.write_text(
        """policy_version: test_policy\nstrategies:\n  s:\n    rules:\n      RISK_ON_DIFFUSION: {enabled: true, weight_multiplier: 1.2}\n      STRESS: {enabled: false, weight_multiplier: 0.0}\n""",
        encoding="utf-8",
    )
    regime = pd.DataFrame({
        "trade_date": pd.to_datetime(["2025-01-01", "2025-01-02"]),
        "status": ["RISK_ON_DIFFUSION", "STRESS"],
    })
    plan = research_activation_plan(regime, {"s": "v1"}, policy)
    assert plan.gate_mode.unique().tolist() == ["research_counterfactual"]
    assert plan.policy_version.unique().tolist() == ["test_policy"]
    assert plan.weight_multiplier.tolist() == [1.2, 0.0]

    policy.write_text(
        """policy_version: forward_policy\nevidence_class: forward_holdout_candidate\nstrategies:\n  s:\n    rules:\n      RISK_ON_DIFFUSION: {enabled: true, weight_multiplier: 1.0}\n""",
        encoding="utf-8",
    )
    forward_plan = research_activation_plan(regime.iloc[[0]], {"s": "v1"}, policy)
    assert forward_plan.gate_mode.unique().tolist() == ["forward_holdout_candidate"]


def test_gate_evidence_status_does_not_promote_counterfactual():
    dates = pd.date_range("2025-01-01", periods=3, freq="D")
    plan = pd.DataFrame({
        "trade_date": dates,
        "strategy_id": "s",
        "policy_version": "p1",
        "gate_mode": "research_counterfactual",
    })

    class Periods:
        def label(self, value):
            return ["research", "validation", "lockbox"][int((pd.Timestamp(value) - dates[0]).days)]

    board = gate_evidence_status_board(plan, periods=Periods(), forward_paper_days=60)
    assert board.loc[0, "independent_holdout_status"] == "NOT_INDEPENDENT"
    assert "research_counterfactual" in board.loc[0, "reason"]


def test_forward_gate_board_reads_immutable_session_plans(tmp_path):
    book = tmp_path / "book" / "sessions" / "trade_date=2026-07-20"
    book.mkdir(parents=True)
    pd.DataFrame({
        "trade_date": ["2026-07-20"], "strategy_id": ["s"],
        "weight_multiplier": [0.0], "regime_status": ["STRESS"],
        "enabled": [True], "gate_mode": ["forward_holdout_candidate"],
        "policy_version": ["p1"],
    }).to_csv(book / "activation_candidate_plan.csv", index=False)
    _seal_forward_session(book, {
        "book_kind": "FORWARD", "status": "COMPLETE", "trade_date": "2026-07-20",
        "created_at": "2026-07-20T18:00:00+08:00",
    })
    paper = pd.DataFrame({"strategy_id": ["s"], "trade_date": pd.to_datetime(["2026-07-20"]), "net_return": [-0.1]})
    board = forward_gate_board(paper, book.parent.parent)
    assert board.period_label.tolist() == ["forward_paper"]
    assert board.policy_ann_return.iloc[0] == 0.0
    assert board.counterfactual_status.iloc[0] == "same_days_neutral_vs_forward_policy"


def test_forward_gate_evidence_requires_frozen_candidate_and_observation_window(tmp_path):
    session = tmp_path / "book" / "sessions" / "trade_date=2026-07-20"
    session.mkdir(parents=True)
    pd.DataFrame({
        "trade_date": ["2026-07-20"], "strategy_id": ["s"],
        "gate_mode": ["forward_holdout_candidate"], "policy_version": ["p1"],
    }).to_csv(session / "activation_candidate_plan.csv", index=False)
    _seal_forward_session(session, {
        "book_kind": "FORWARD", "status": "COMPLETE", "trade_date": "2026-07-20",
        "created_at": "2026-07-20T18:00:00+08:00",
    })

    short = forward_gate_evidence_status_board(
        tmp_path / "book", policy_frozen_before="2026-07-18", forward_paper_days=10,
    )
    assert short.independent_holdout_status.iloc[0] == "NOT_INDEPENDENT"
    assert "10 days" in short.reason.iloc[0]

    enough = forward_gate_evidence_status_board(
        tmp_path / "book", policy_frozen_before="2026-07-18", forward_paper_days=60,
    )
    assert enough.independent_holdout_status.iloc[0] == "PASS"
    assert enough.evidence_scope.iloc[0] == "forward_holdout"


def test_forward_session_days_count_complete_sessions_without_pnl(tmp_path):
    sessions = tmp_path / "book" / "sessions"
    first = sessions / "trade_date=2026-07-20"
    second = sessions / "trade_date=2026-07-21"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    _seal_forward_session(first, {
        "book_kind": "FORWARD", "status": "COMPLETE", "trade_date": "2026-07-20",
        "created_at": "2026-07-20T18:00:00+08:00",
    })
    _seal_forward_session(second, {
        "book_kind": "FORWARD", "status": "COMPLETE", "trade_date": "2026-07-21",
        "created_at": "2026-07-27T18:00:00+08:00",
    })
    assert _complete_forward_session_days(tmp_path / "book") == 1


def test_forward_session_days_exclude_manifest_only_sessions(tmp_path):
    session = tmp_path / "book" / "sessions" / "trade_date=2026-07-20"
    session.mkdir(parents=True)
    (session / "manifest.json").write_text(json.dumps({
        "book_kind": "FORWARD", "status": "COMPLETE", "trade_date": "2026-07-20",
        "created_at": "2026-07-20T18:00:00+08:00",
        "artifacts": {"missing.parquet": "deadbeef"},
    }), encoding="utf-8")

    assert _complete_forward_session_days(tmp_path / "book") == 0


def test_longitudinal_review_does_not_overwrite_existing_packet(tmp_path):
    run = tmp_path / "run"
    _write_run(run, "run", 0.01)
    out = tmp_path / "out"
    build_longitudinal_review([run], out)
    with __import__("pytest").raises(FileExistsError, match="overwrite=True"):
        build_longitudinal_review([run], out)
    stale = out / "stale_artifact.txt"
    stale.write_text("stale", encoding="utf-8")
    build_longitudinal_review([run], out, overwrite=True)
    assert not stale.exists()


def test_paper_comparison_marks_version_mismatch(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    (run / "manifest.json").write_text(json.dumps({
        "run_id": "run", "start": "2025-01-01", "end": "2025-01-03",
        "primary_scenario": "s", "periods": {
            "research": ["2021-01-01", "2022-12-31"],
            "validation": ["2023-01-01", "2024-12-31"],
            "lockbox": ["2025-01-01", "2026-12-31"],
        },
    }), encoding="utf-8")
    pd.DataFrame({"strategy_id": ["s"], "strategy_version": ["v2"], "scenario_id": ["s"],
                  "trade_date": pd.to_datetime(["2025-01-02"]), "net_return": [0.01],
                  "gross_return": [0.01], "active_positions": [1], "capital_usage": [0.1]}).to_parquet(
                      run / "all_strategy_daily_pnl.parquet", index=False)
    _seal_run(run)
    paper = tmp_path / "paper"
    paper.mkdir()
    pd.DataFrame({"strategy_id": ["s"], "strategy_version": ["v1"], "trade_date": pd.to_datetime(["2025-01-02"]),
                  "net_return": [0.02]}).to_parquet(paper / "paper_daily_pnl.parquet", index=False)
    out = build_longitudinal_review([run], tmp_path / "out", paper)
    comparison = pd.read_csv(out / "paper_vs_backtest_comparison.csv")
    assert comparison.version_match.tolist() == [False]
    gate_evidence = pd.read_csv(out / "review_gate_evidence_status.csv")
    assert gate_evidence.forward_paper_days.eq(0).all()


def test_longitudinal_review_accepts_first_forward_session_without_pnl(tmp_path):
    run = tmp_path / "run"
    _write_run(run, "run", 0.01)
    paper = tmp_path / "paper"
    paper.mkdir()
    pd.DataFrame().to_parquet(paper / "paper_daily_pnl.parquet", index=False)
    (paper / "book_config.json").write_text(json.dumps({"book_kind": "FORWARD"}), encoding="utf-8")
    out = build_longitudinal_review([run], tmp_path / "out", paper)
    payload = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert payload["paper"]["rows"] == 0
    assert payload["paper"]["date_min"] is None
    assert (out / "review_forward_gate_board.csv").exists()


def test_lhb_horizon_diagnosis_compares_held_days():
    holdings = pd.DataFrame({
        "tranche_id": ["a", "a", "a", "b", "b", "b"],
        "strategy_id": ["lhb_overlay"] * 6,
        "day_index": [0, 1, 2, 0, 1, 2],
        "entry_filled_notional": [100, 0, 0, 100, 0, 0],
        "portfolio_weight": [0.05] * 6,
        "net_contribution": [0.001, -0.002, -0.003, -0.001, 0.001, 0.002],
    })
    board = lhb_horizon_diagnosis_board(holdings)
    assert board.horizon_days.tolist() == [1, 2, 3]
    assert board.mean_sleeve_contribution.tolist() == pytest.approx([0.0, -0.01, -0.02])
