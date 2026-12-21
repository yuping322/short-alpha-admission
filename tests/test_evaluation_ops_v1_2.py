"""Comprehensive tests for SAA evaluation operationalization v1.2 upgrades."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.data.health import validate_required_columns, validate_stock_daily_contract
from short_alpha_admission.review.decision import decision_table
from short_alpha_admission.review.execution_quality import evaluate_capital_tier_execution
from short_alpha_admission.review.gate_profiles import (
    EvaluationGateProfile,
    list_gate_profiles,
    load_gate_profile,
    load_gate_profile_from_yaml,
)
from short_alpha_admission.review.ledger import TrialLedger, record_evaluation_trials
from short_alpha_admission.review.longitudinal import build_monthly_alpha_decay_report


def _minimal_boards(strategy_id: str = "s1", *, lockbox_sharpe: float = 1.5, annual_turnover: float = 35.0):
    strategy_board = pd.DataFrame(
        [
            {
                "strategy_id": strategy_id,
                "strategy_version": "1.0",
                "annual_turnover": annual_turnover,
            }
        ]
    )
    period_board = pd.DataFrame(
        [
            {
                "strategy_id": strategy_id,
                "strategy_version": "1.0",
                "period_label": "validation",
                "sharpe": 1.2,
                "ann_return": 0.12,
                "total_return": 0.12,
                "max_drawdown": -0.05,
                "n_days": 252,
                "total_turnover": annual_turnover,
                "net_excess_return": 0.05,
                "has_benchmark_excess": True,
            },
            {
                "strategy_id": strategy_id,
                "strategy_version": "1.0",
                "period_label": "lockbox",
                "sharpe": lockbox_sharpe,
                "ann_return": 0.15,
                "total_return": 0.15,
                "max_drawdown": -0.06,
                "n_days": 252,
                "total_turnover": annual_turnover,
                "net_excess_return": 0.06,
                "has_benchmark_excess": True,
            },
        ]
    )
    engineering = pd.DataFrame(
        [
            {
                "strategy_id": strategy_id,
                "engineering_status": "PASS",
                "data_status": "PASS",
                "trial_census_status": "complete",
            }
        ]
    )
    return strategy_board, period_board, engineering


def test_stock_daily_contract_exempts_ipo_first_trade_but_blocks_real_nulls() -> None:
    # 1. Early NEEQ/BSE first-trade row (920974.BJ) with pre_close=NaN -> exempted (PASS)
    df_ipo = pd.DataFrame(
        {
            "stock_code": ["920974.BJ", "600519.SH", "600519.SH"],
            "trade_date": ["2015-02-02", "2015-02-02", "2015-02-03"],
            "open": [10.0, 100.0, 101.0],
            "high": [11.0, 102.0, 103.0],
            "low": [9.5, 99.0, 100.0],
            "close": [10.5, 101.0, 102.0],
            "pre_close": [np.nan, 100.0, 101.0],
            "change_pct": [np.nan, 0.01, 0.0099],
        }
    )
    res_ipo = validate_stock_daily_contract(df_ipo)
    assert res_ipo["status"] == "PASS"
    assert res_ipo["exempted_first_trade_rows"] == 1
    assert res_ipo["invalid_change_pct_nulls"] == 0

    # 2. Real missing change_pct on a normal trading day with valid pre_close > 0 -> BLOCK
    df_bad = df_ipo.copy()
    df_bad.loc[2, "change_pct"] = np.nan
    res_bad = validate_stock_daily_contract(df_bad)
    assert res_bad["status"] == "BLOCK"
    assert res_bad["invalid_change_pct_nulls"] == 1
    assert "change_pct_null_with_valid_pre_close" in str(res_bad["reason"])

    # 3. validate_required_columns explicit exempt_mask support
    mask = pd.Series([True, False, False])
    assert validate_required_columns(df_ipo, ["change_pct"], min_non_null_rate=0.99, exempt_mask={"change_pct": mask}) is None


def test_gate_profiles_builtin_yaml_and_capital_tier_linkage(tmp_path: Path) -> None:
    profiles = list_gate_profiles()
    assert set(profiles) == {"etf_orthogonal", "event_driven", "high_attack_spear", "pure_equity_lowfreq", "short_cycle"}

    lowfreq = load_gate_profile("pure_equity_lowfreq")
    short = load_gate_profile("short_cycle")
    assert lowfreq.max_annual_turnover == 24.0
    assert short.max_annual_turnover == 60.0

    # YAML loader
    yml = tmp_path / "custom_profiles.yaml"
    yml.write_text(
        "profiles:\n"
        "  custom_track:\n"
        "    max_annual_turnover: 32.0\n"
        "    min_fill_ratio: 0.70\n"
        "    capital_tiers: ['50w', '100w']\n",
        encoding="utf-8",
    )
    custom = load_gate_profile_from_yaml(yml, "custom_track")
    assert isinstance(custom, EvaluationGateProfile)
    assert custom.max_annual_turnover == 32.0
    assert custom.min_fill_ratio == 0.70
    assert custom.capital_tiers == ("50w", "100w")

    # Decide promotions honors gate_profile (turnover=35 fails pure_equity_lowfreq=24 but passes short_cycle=60)
    sb, pb, eng = _minimal_boards("s1", annual_turnover=35.0)
    hb = pd.DataFrame([{"strategy_id": "s1", "annual_turnover": 35.0}])
    res_low = decision_table(sb, pb, eng, health_board=hb, strict_gates=True, gate_profile="pure_equity_lowfreq")
    res_short = decision_table(sb, pb, eng, health_board=hb, strict_gates=True, gate_profile="short_cycle")
    assert "turnover_cap_failed" in res_low["decision_reason"].iloc[0]
    assert "turnover_cap_failed" not in res_short["decision_reason"].iloc[0]
    assert res_short["gate_profile"].iloc[0] == "short_cycle"

    # evaluate_capital_tier_execution honors gate_profile thresholds
    exec_df = pd.DataFrame(
        {
            "strategy_id": ["s1"] * 10,
            "requested_notional": [100_000.0] * 10,
            "filled_notional": [65_000.0] * 10,
            "fill_ratio": [0.65] * 10,  # passes lowfreq=0.60, fails etf_orthogonal=0.80
            "reject_reason": [""] * 10,
        }
    )
    daily_df = pd.DataFrame({"strategy_id": ["s1"] * 5, "gross_exposure": [0.50] * 5, "capital_usage": [0.50] * 5})
    tier_low = evaluate_capital_tier_execution({"100w": (exec_df, daily_df)}, gate_profile="pure_equity_lowfreq")
    tier_etf = evaluate_capital_tier_execution({"100w": (exec_df, daily_df)}, gate_profile="etf_orthogonal")
    assert bool(tier_low["tier_passed"].iloc[0]) is True
    assert bool(tier_etf["tier_passed"].iloc[0]) is False


def test_trial_ledger_auto_recording_and_tamper_block_in_decision_table(tmp_path: Path) -> None:
    ledger_path = tmp_path / "trial_ledger.jsonl"
    sb, pb, eng = _minimal_boards("strat_alpha", lockbox_sharpe=1.42)

    out1 = decision_table(
        sb,
        pb,
        eng,
        trial_ledger_path=ledger_path,
        experiment_family="pure_equity_v1",
    )
    assert int(out1["ledger_trial_count"].iloc[0]) == 1
    assert bool(out1["ledger_chain_valid"].iloc[0]) is True
    assert TrialLedger(ledger_path).verify_chain() is True

    # Record a second distinct strategy in the same family
    ok_chain, counts = record_evaluation_trials(
        ledger_path,
        experiment_family="pure_equity_v1",
        period_board=pb.assign(strategy_id="strat_beta"),
    )
    assert ok_chain is True
    assert counts["pure_equity_v1"] == 2

    # Tamper with ledger file -> decision_table must DataBlocked with trial_ledger_tampered
    raw = ledger_path.read_text(encoding="utf-8")
    ledger_path.write_text(raw.replace("1.42", "9.99", 1), encoding="utf-8")
    out_tampered = decision_table(
        sb,
        pb,
        eng,
        trial_ledger_path=ledger_path,
        experiment_family="pure_equity_v1",
    )
    assert out_tampered["admission_decision"].iloc[0] == "DataBlocked"
    assert "trial_ledger_tampered" in out_tampered["decision_reason"].iloc[0]
    assert bool(out_tampered["ledger_chain_valid"].iloc[0]) is False


def test_daily_paper_ci_deviation_summary_and_markdown_rendering(tmp_path: Path) -> None:
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "run_daily_paper_ci.py"
    spec = importlib.util.spec_from_file_location("run_daily_paper_ci_mod", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    session_dir = tmp_path / "sessions" / "trade_date=2026-12-19"
    session_dir.mkdir(parents=True)
    # Missing file -> graceful empty DataFrame
    assert mod._compute_paper_deviation_summary(session_dir, tmp_path).empty

    # Present deviation_attribution.parquet -> computes summary & renders WATCH badge
    pd.DataFrame(
        {
            "strategy_id": ["s_ok"] * 10 + ["s_drift"] * 10,
            "total_gap": [-0.00002] * 10 + [-0.0005] * 10,
            "unexplained": [0.001] * 10 + [0.004] * 10,
        }
    ).to_parquet(session_dir / "deviation_attribution.parquet", index=False)

    dev_sum = mod._compute_paper_deviation_summary(session_dir, tmp_path)
    assert len(dev_sum) == 2
    md = mod._render_paper_deviation_section(dev_sum)
    assert "模拟盘 vs 回测偏差监控" in md
    assert "`s_drift`" in md and "**WATCH**" in md
    assert "`s_ok`" in md and "**PASS**" in md


def test_build_monthly_alpha_decay_report_lifecycle_actions() -> None:
    dates = pd.bdate_range("2024-01-02", periods=520)
    df = pd.DataFrame(
        {
            "strategy_id": ["s_healthy"] * len(dates) + ["s_decaying"] * len(dates),
            "trade_date": list(dates) + list(dates),
            "net_excess": [0.0006] * len(dates) + [-0.0004] * len(dates),
        }
    )
    paper_dev = pd.DataFrame(
        [
            {"strategy_id": "s_healthy", "paper_drift_passed": True},
            {"strategy_id": "s_decaying", "paper_drift_passed": True},
        ]
    )
    report = build_monthly_alpha_decay_report(df, paper_deviation_board=paper_dev)
    assert not report.empty
    latest = report.sort_values("as_of_month").groupby("strategy_id").tail(1).set_index("strategy_id")
    assert latest.loc["s_healthy", "decay_status"] == "ACTIVE"
    assert latest.loc["s_healthy", "lifecycle_action"] == "KEEP"
    assert latest.loc["s_decaying", "decay_status"] == "RETIRE_CANDIDATE"
    assert latest.loc["s_decaying", "lifecycle_action"] == "RETIRE_REVIEW"

    # Paper drift failure overrides healthy backtest into DOWNWEIGHT_50PCT
    paper_dev_bad = pd.DataFrame([{"strategy_id": "s_healthy", "paper_drift_passed": False}])
    report_drift = build_monthly_alpha_decay_report(
        df[df["strategy_id"] == "s_healthy"], paper_deviation_board=paper_dev_bad
    )
    assert report_drift["lifecycle_action"].iloc[-1] == "DOWNWEIGHT_50PCT"


def test_unknown_gate_profile_raises() -> None:
    with pytest.raises(KeyError, match="Unknown evaluation gate profile"):
        load_gate_profile("nonexistent_profile")
