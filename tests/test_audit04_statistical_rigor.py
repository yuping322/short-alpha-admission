"""Adversarial regression tests for Audit 04 (A04-01 ~ A04-11 P0/P1 statistical & overfitting fixes)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.execution.accounting import calendarize_daily
from short_alpha_admission.review.combination import combination_board
from short_alpha_admission.review.core import metrics
from short_alpha_admission.review.decision import decision_table
from short_alpha_admission.review.execution_quality import capacity_board
from short_alpha_admission.review.gate import (
    activation_gate_board,
    gate_board,
    gate_evidence_status_board,
)
from short_alpha_admission.review.overlap import holding_overlap
from short_alpha_admission.review.periods import period_board
from short_alpha_admission.review.similarity import build_alpha_similarity_board
from short_alpha_admission.review.style import style_attribution
from short_alpha_admission.review.trial_census import trial_census
from short_alpha_admission_extensions.research.pure_alpha_gate import (
    factor_alpha,
    residual_dispersion,
)


class _Periods:
    def __init__(self, val_start: str, val_end: str, lock_start: str, lock_end: str) -> None:
        self.val_start = pd.Timestamp(val_start)
        self.val_end = pd.Timestamp(val_end)
        self.lock_start = pd.Timestamp(lock_start)
        self.lock_end = pd.Timestamp(lock_end)

    def label(self, dt) -> str:
        ts = pd.Timestamp(dt)
        if self.val_start <= ts <= self.val_end:
            return "validation"
        if self.lock_start <= ts <= self.lock_end:
            return "lockbox"
        return "research"


def _passing_companions(sid: str) -> dict[str, pd.DataFrame]:
    return {
        "strategy_board": pd.DataFrame([{"strategy_id": sid, "strategy_version": "v1"}]),
        "engineering": pd.DataFrame([{
            "strategy_id": sid,
            "engineering_status": "PASS",
            "data_status": "PASS",
            "data_issues": "",
            "trial_census_status": "populated",
        }]),
        "combo_marginal": pd.DataFrame([{
            "candidate_strategy_id": sid,
            "delta_total_return_vs_base": 0.08,
            "delta_sharpe_vs_base": 0.15,
            "delta_max_drawdown": 0.0,
        }]),
        "overlap_risk": pd.DataFrame([{
            "left_strategy_id": sid,
            "right_strategy_id": "base_s",
            "pnl_corr": 0.10,
            "same_crash_jaccard": 0.05,
            "same_experiment_family": False,
            "family_variant_corr": np.nan,
            "evidence_status": "ok",
        }]),
        "capacity": pd.DataFrame([{"strategy_id": sid, "fill_ratio": 0.95}]),
        "style_attribution": pd.DataFrame([{"strategy_id": sid, "exposure_status": "PASS"}]),
        "forward_evidence": pd.DataFrame([{"strategy_id": sid, "complete_sessions": 60}]),
    }


def test_a04_01_tiny_sample_cannot_promote_and_metrics_uses_sample_std() -> None:
    """A04-01: n_days=5 tiny sample must not pass historical gate; metrics uses ddof=1."""
    s = pd.Series([0.01, 0.02, 0.03])
    m = metrics(s)
    expected_sr = float(s.mean() / s.std(ddof=1) * np.sqrt(252))
    assert m["sharpe"] == pytest.approx(expected_sr)

    pb = pd.DataFrame([
        {"strategy_id": "tiny", "period_label": "validation", "n_days": 5, "mean": 0.01, "sharpe": 5.0, "max_drawdown": 0.0},
        {"strategy_id": "tiny", "period_label": "lockbox", "n_days": 5, "mean": 0.01, "sharpe": 5.0, "max_drawdown": 0.0},
    ])
    c = _passing_companions("tiny")
    dec = decision_table(
        c["strategy_board"], pb, c["engineering"],
        combo_marginal=c["combo_marginal"], capacity=c["capacity"],
        style_attribution=c["style_attribution"], forward_evidence=c["forward_evidence"],
        overlap_risk=c["overlap_risk"],
    )
    assert dec.loc[0, "admission_decision"] == "Watch"
    assert "validation_or_lockbox_insufficient_sample" in dec.loc[0, "decision_reason"]


def test_a04_02_single_bp_sparse_zero_padded_strategy_cannot_promote() -> None:
    """A04-02: 1 trade of +1bp padded with 251 zeros must not be promoted."""
    dates = pd.bdate_range("2024-01-02", periods=504)
    periods = _Periods(dates[0], dates[251], dates[252], dates[503])
    raw = pd.DataFrame([
        {"strategy_id": "one_bp", "strategy_version": "v1", "scenario_id": "base",
         "trade_date": dates[10], "net_return": 0.0001, "capital_usage": 0.1, "active_positions": 1},
        {"strategy_id": "one_bp", "strategy_version": "v1", "scenario_id": "base",
         "trade_date": dates[300], "net_return": 0.0001, "capital_usage": 0.1, "active_positions": 1},
    ])
    cal = calendarize_daily(raw, pd.DataFrame({"trade_date": dates}))
    pb = period_board(cal, periods)
    c = _passing_companions("one_bp")
    dec = decision_table(
        c["strategy_board"], pb, c["engineering"], primary_scenario="base",
        combo_marginal=c["combo_marginal"], capacity=c["capacity"],
        style_attribution=c["style_attribution"], forward_evidence=c["forward_evidence"],
        overlap_risk=c["overlap_risk"],
    )
    assert dec.loc[0, "admission_decision"] == "Watch"
    assert "validation_or_lockbox_insufficient_sample" in dec.loc[0, "decision_reason"]


def test_a04_03_gate_board_and_evidence_status_small_sample_and_freeze_boundary() -> None:
    """A04-03: 1-day gate_board is small_sample; gate_evidence_status_board checks lockbox freeze & min days."""
    d2 = pd.bdate_range("2025-01-02", periods=2)
    strat = pd.DataFrame({"strategy_id": ["s1", "s1"], "trade_date": d2, "net_return": [0.01, -0.01]})
    gsig = pd.DataFrame({
        "gate_id": ["g1", "g1"], "gate_version": ["v1", "v1"], "target_strategy_id": ["s1", "s1"],
        "trade_date": d2, "gate_on": [True, False], "gate_strength": [1.0, 0.0],
    })
    gb = gate_board(strat, gsig)
    assert gb.loc[0, "evidence_status"] == "small_sample"

    # activation_gate_board with 19 on days and 1 off day must be small_sample
    d20 = pd.bdate_range("2025-01-02", periods=20)
    act_daily = pd.DataFrame({"strategy_id": "s1", "trade_date": d20, "net_return": 0.001})
    act_plan = pd.DataFrame({
        "strategy_id": "s1", "trade_date": d20,
        "weight_multiplier": [1.0] * 19 + [0.0],
        "regime_status": ["RISK_ON"] * 20,
        "enabled": [True] * 19 + [False],
    })
    agb = activation_gate_board(act_daily, act_plan)
    assert agb.loc[0, "evidence_status"] == "small_sample"

    # gate_evidence_status_board: 1 lockbox day + 1 forward day must NOT PASS
    p = _Periods("2024-01-01", "2024-12-31", "2025-01-01", "2025-12-31")
    act_1d = pd.DataFrame([{
        "trade_date": pd.Timestamp("2025-01-05"), "strategy_id": "s1",
        "policy_version": "v1", "gate_mode": "forward_holdout_candidate",
    }])
    ges_1d = gate_evidence_status_board(act_1d, periods=p, policy_frozen_before="2025-01-04", forward_paper_days=1)
    assert ges_1d.loc[0, "independent_holdout_status"] == "NOT_INDEPENDENT"

    # Full history with policy frozen before lockbox & >= 20 lockbox days & >= 60 forward days MUST PASS
    lock_dates = pd.bdate_range("2025-01-02", periods=30)
    act_full = pd.DataFrame(
        [{"trade_date": pd.Timestamp("2023-06-01"), "strategy_id": "s1", "policy_version": "v1", "gate_mode": "forward_holdout_candidate"}]
        + [{"trade_date": dt, "strategy_id": "s1", "policy_version": "v1", "gate_mode": "forward_holdout_candidate"} for dt in lock_dates]
    )
    ges_full = gate_evidence_status_board(act_full, periods=p, policy_frozen_before="2024-12-31", forward_paper_days=60)
    assert ges_full.loc[0, "independent_holdout_status"] == "PASS"


def test_a04_04_trial_census_dsr_penalizes_heavy_multiple_testing() -> None:
    """A04-04: High tested_variants with weak lockbox Sharpe must fail DSR multiple-testing gate."""
    card = SimpleNamespace(
        strategy_id="overfit_s",
        version="v1",
        raw={"evidence": {"trial_census_status": "populated", "tested_variants": 100, "selection_count": 500}},
    )
    census = trial_census([card])
    assert census.loc[0, "dsr_status"] == "READY"

    pb = pd.DataFrame([
        {"strategy_id": "overfit_s", "period_label": "validation", "n_days": 120, "mean": 0.0005, "sharpe": 0.9, "max_drawdown": -0.08},
        {"strategy_id": "overfit_s", "period_label": "lockbox", "n_days": 120, "mean": 0.0005, "sharpe": 0.7, "max_drawdown": -0.08},
    ])
    c = _passing_companions("overfit_s")
    c["engineering"]["tested_variants"] = 100
    dec = decision_table(
        c["strategy_board"], pb, c["engineering"],
        combo_marginal=c["combo_marginal"], capacity=c["capacity"],
        style_attribution=c["style_attribution"], forward_evidence=c["forward_evidence"],
        overlap_risk=c["overlap_risk"],
    )
    assert dec.loc[0, "admission_decision"] == "Watch"
    assert "dsr_multiple_testing_failed" in dec.loc[0, "decision_reason"]


def test_a04_05_combination_single_base_loo_finite_and_tiny_noise_delta_rejected() -> None:
    """A04-05: leave_one_out with 1 base strategy produces finite zero-portfolio metrics; microscopic delta_sharpe rejected."""
    dates = pd.bdate_range("2024-01-02", periods=100)
    base_daily = pd.DataFrame({"strategy_id": "base_core", "trade_date": dates, "net_return": 0.001, "capital_usage": 0.9})
    board = combination_board(base_daily, {"base_core": 0.60})
    loo = board[board["comparison"] == "leave_one_out"].iloc[0]
    assert np.isfinite(loo["total_return"])
    assert loo["total_return"] == pytest.approx(0.0)

    # Microscopic noise delta_sharpe (+0.005) must not pass combo_marginal gate
    pb = pd.DataFrame([
        {"strategy_id": "noisy", "period_label": "validation", "n_days": 252, "mean": 0.001, "sharpe": 2.5, "max_drawdown": -0.05},
        {"strategy_id": "noisy", "period_label": "lockbox", "n_days": 252, "mean": 0.001, "sharpe": 2.5, "max_drawdown": -0.05},
    ])
    c = _passing_companions("noisy")
    c["combo_marginal"] = pd.DataFrame([{
        "candidate_strategy_id": "noisy",
        "delta_total_return_vs_base": 0.001,
        "delta_sharpe_vs_base": 0.005,
        "delta_max_drawdown": -0.001,
    }])
    dec = decision_table(
        c["strategy_board"], pb, c["engineering"],
        combo_marginal=c["combo_marginal"], capacity=c["capacity"],
        style_attribution=c["style_attribution"], forward_evidence=c["forward_evidence"],
        overlap_risk=c["overlap_risk"],
    )
    assert dec.loc[0, "admission_decision"] == "Watch"
    assert "combo_marginal_gate_failed" in dec.loc[0, "decision_reason"]


def test_a04_07_cross_family_hidden_microcap_crowding_blocked_and_similarity_filters_zeros() -> None:
    """A04-07: Cross-family high pnl_corr/crash overlap must block Promote; similarity filters jointly inactive zero days."""
    pb = pd.DataFrame([
        {"strategy_id": "micro_even", "period_label": "validation", "n_days": 252, "mean": 0.001, "sharpe": 2.5, "max_drawdown": -0.08},
        {"strategy_id": "micro_even", "period_label": "lockbox", "n_days": 252, "mean": 0.001, "sharpe": 2.5, "max_drawdown": -0.08},
    ])
    c = _passing_companions("micro_even")
    c["overlap_risk"] = pd.DataFrame([{
        "left_strategy_id": "micro_even",
        "right_strategy_id": "micro_odd",
        "pnl_corr": 0.92,
        "same_crash_jaccard": 0.85,
        "same_experiment_family": False,
        "family_variant_corr": np.nan,
        "evidence_status": "ok",
    }])
    dec = decision_table(
        c["strategy_board"], pb, c["engineering"],
        combo_marginal=c["combo_marginal"], capacity=c["capacity"],
        style_attribution=c["style_attribution"], forward_evidence=c["forward_evidence"],
        overlap_risk=c["overlap_risk"],
    )
    assert dec.loc[0, "admission_decision"] == "Watch"
    assert "cross_strategy_overlap_high" in dec.loc[0, "decision_reason"]

    # similarity.py must ignore jointly inactive 0-return calendarized days (100 shared zeros + 10 opposite active days)
    dates = pd.bdate_range("2025-01-02", periods=110)
    ret_a = [0.0] * 100 + [0.01, 0.02, 0.03, 0.04, 0.05, 0.01, 0.02, 0.03, 0.04, 0.05]
    ret_b = [0.0] * 100 + [0.05, 0.04, 0.03, 0.02, 0.01, 0.05, 0.04, 0.03, 0.02, 0.01]
    daily = pd.concat([
        pd.DataFrame({"strategy_id": "a", "trade_date": dates, "net_return": ret_a, "active_positions": [0] * 100 + [1] * 10}),
        pd.DataFrame({"strategy_id": "b", "trade_date": dates, "net_return": ret_b, "active_positions": [0] * 100 + [1] * 10}),
    ], ignore_index=True)
    board = build_alpha_similarity_board(pd.DataFrame(), daily_returns=daily)
    assert board.loc[0, "raw_return_corr"] < -0.95


def test_a04_08_style_attribution_reports_industry_concentration() -> None:
    """A04-08: style_attribution must expose industry concentration when industry column is present."""
    holdings = pd.DataFrame([
        {"strategy_id": "s1", "trade_date": pd.Timestamp("2025-01-02"), "stock_code": "000001.SZ", "weight": 0.6, "industry": "电子"},
        {"strategy_id": "s1", "trade_date": pd.Timestamp("2025-01-02"), "stock_code": "000002.SZ", "weight": 0.4, "industry": "电子"},
    ])
    sty = style_attribution(holdings)
    assert "top_industry" in sty.columns
    assert "top_industry_weight" in sty.columns
    assert "industry_hhi" in sty.columns
    assert sty.loc[0, "top_industry"] == "电子"
    assert sty.loc[0, "top_industry_weight"] == pytest.approx(1.0)
    assert sty.loc[0, "industry_hhi"] == pytest.approx(1.0)


def test_a04_09_holding_overlap_does_not_dilute_sparse_strategies_on_empty_union_days() -> None:
    """A04-09: Two 100%-identical sparse strategies active 20/100 days must have Jaccard == 1.0."""
    dates = pd.bdate_range("2024-01-02", periods=100)
    rows = []
    for i, dt in enumerate(dates):
        rows.append({"strategy_id": "resident", "trade_date": dt, "stock_code": "600519.SH", "weight": 1.0})
        if i < 20:
            rows.append({"strategy_id": "sp1", "trade_date": dt, "stock_code": "000001.SZ", "weight": 1.0})
            rows.append({"strategy_id": "sp2", "trade_date": dt, "stock_code": "000001.SZ", "weight": 1.0})
    ho = holding_overlap(pd.DataFrame(rows))
    pair = ho[(ho["left_strategy_id"] == "sp1") & (ho["right_strategy_id"] == "sp2")].iloc[0]
    assert pair["mean_position_jaccard"] == pytest.approx(1.0)
    assert pair["mean_weight_overlap"] == pytest.approx(1.0)
    assert pair["overlap_days"] == 20


def test_a04_10_pure_alpha_gate_requires_significant_alpha_t_and_abs_corr_and_stress_returns(tmp_path: Path) -> None:
    """A04-10: Low-R2 insignificant noise/Gold Beta must FAIL Gate 4; negative corr fails Gate 3; missing --stress-returns errors."""
    rng = np.random.default_rng(2026)
    dates = pd.bdate_range("2023-01-03", periods=504)
    factors = pd.DataFrame(rng.normal(0, 0.01, (len(dates), 5)), index=dates, columns=["MKT", "SMB", "HML", "MOM", "LOWVOL"])
    # Insignificant slight positive drift (alpha_t ~ 0.15, r2 ~ 0.01)
    gold_beta = pd.Series(0.05 * factors["MKT"].to_numpy() + rng.normal(0.0001, 0.008, len(dates)), index=dates)
    fit = factor_alpha(gold_beta, factors)
    assert fit["r2"] < 0.35
    assert fit["alpha_t"] < 1.8
    assert fit["pass"] is False

    # Strong negative residual correlation (-0.95) must FAIL Gate 3
    bench = pd.DataFrame({"CSI300": factors["MKT"]}, index=dates)
    eng = pd.Series(rng.normal(0.001, 0.008, len(dates)), index=dates)
    anti = -eng + rng.normal(0, 1e-4, len(dates))
    g3 = residual_dispersion(anti, pd.DataFrame({"e1": eng}), bench)
    assert g3["pass"] is False

    # eval_pure_alpha_gate.py must reject omitting --stress-returns when stress-bps > cost-bps
    ret_csv = tmp_path / "ret.csv"
    pd.DataFrame({"trade_date": dates, "net_return": 0.001, "gross_turnover": 0.05}).to_csv(ret_csv, index=False)
    proc = subprocess.run(
        [
            sys.executable, "scripts/eval_pure_alpha_gate.py",
            "--returns", str(ret_csv), "--strategy-id", "s1", "--asset-class", "etf",
            "--style", "resident", "--accounting", "next_open_brentq",
            "--cost-bps", "10", "--stress-bps", "20", "--output", str(tmp_path / "out.json"),
        ],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode != 0


def test_a04_11_capacity_board_uses_notional_weighted_fill_ratio() -> None:
    """A04-11: capacity_board fill_ratio must be notional-weighted, not unweighted mean."""
    execs = pd.DataFrame([
        # 10 tiny signals with 100% fill (1,000 CNY each = 10,000 total)
        *[{"strategy_id": "s1", "can_enter": True, "fill_ratio": 1.0, "requested_notional": 1_000.0, "filled_notional": 1_000.0} for _ in range(10)],
        # 1 large signal with 5% fill (1,000,000 CNY requested, 50,000 filled)
        {"strategy_id": "s1", "can_enter": True, "fill_ratio": 0.05, "requested_notional": 1_000_000.0, "filled_notional": 50_000.0},
    ])
    cap = capacity_board(execs, pd.DataFrame(), None)
    expected = 60_000.0 / 1_010_000.0
    assert cap.loc[0, "fill_ratio"] == pytest.approx(expected, rel=1e-4)
    assert cap.loc[0, "fill_ratio"] < 0.30


def test_a04_edge_case_hardening_no_new_bugs() -> None:
    """Verify patch edge cases: bool/empty-string tested_variants and pure-on 100d regime."""
    c_bool = SimpleNamespace(
        strategy_id="s", version="v1",
        raw={"evidence": {"trial_census_status": "populated", "tested_variants": True}},
    )
    assert trial_census([c_bool]).loc[0, "dsr_status"] == "UNAVAILABLE"

    pb = pd.DataFrame([
        {"strategy_id": "s", "period_label": "validation", "n_days": 100, "mean": 0.001, "sharpe": 1.5, "max_drawdown": -0.05},
        {"strategy_id": "s", "period_label": "lockbox", "n_days": 100, "mean": 0.001, "sharpe": 1.5, "max_drawdown": -0.05},
    ])
    dec = decision_table(
        pd.DataFrame([{"strategy_id": "s", "strategy_version": "v1"}]),
        pb,
        pd.DataFrame([{"strategy_id": "s", "engineering_status": "PASS", "trial_census_status": "populated", "tested_variants": ""}]),
    )
    assert len(dec) == 1

    d100 = pd.bdate_range("2025-01-02", periods=100)
    agb = activation_gate_board(
        pd.DataFrame({"strategy_id": "s", "trade_date": d100, "net_return": 0.001}),
        pd.DataFrame({"strategy_id": "s", "trade_date": d100, "weight_multiplier": 1.0, "regime_status": "RISK_ON", "enabled": True}),
    )
    assert agb.loc[0, "evidence_status"] == "ok"
