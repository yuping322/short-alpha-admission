"""Regression tests for SAA P0/P1/P2 framework upgrades."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from short_alpha_admission.data.pit import (
    SEASONAL_EVENT_MONTHS,
    align_pit_event_to_trade_date,
    board_price_limit,
    compute_unbuyable_t1_flag,
    validate_pit_ann_date,
)
from short_alpha_admission.execution import (
    GATE_ACTION_TO_CODE,
    apply_forensics_gate,
    encode_gate_action,
    filter_pit_forensics,
)
from short_alpha_admission.paper.monitoring import (
    BrinsonAttribution,
    DecayAlert,
    PoisonGuard,
    SlippageMonitor,
)
from short_alpha_admission.review.decision import decision_table
from short_alpha_admission.review.execution_quality import (
    evaluate_capital_tier_execution,
    summarize_capital_tier_gate,
)
from short_alpha_admission_extensions.config import plugin as config_plugin
from short_alpha_admission_extensions.profile_registry import (
    register_profile,
    unregister_profile,
)


def test_p0_capital_tier_execution_gate_and_decision_downgrade() -> None:
    exec_100w = pd.DataFrame(
        [
            {"strategy_id": "good_s", "fill_ratio": 0.95, "requested_notional": 100_000.0, "filled_notional": 95_000.0, "reject_reason": ""},
            {"strategy_id": "good_s", "fill_ratio": 0.90, "requested_notional": 100_000.0, "filled_notional": 90_000.0, "reject_reason": ""},
            {"strategy_id": "bad_lot_s", "fill_ratio": 0.0, "requested_notional": 5_000.0, "filled_notional": 0.0, "reject_reason": "LOT_TOO_SMALL"},
            {"strategy_id": "bad_lot_s", "fill_ratio": 0.0, "requested_notional": 5_000.0, "filled_notional": 0.0, "reject_reason": "LOT_TOO_SMALL"},
        ]
    )
    daily_100w = pd.DataFrame(
        [
            {"strategy_id": "good_s", "capital_usage": 0.72},
            {"strategy_id": "bad_lot_s", "capital_usage": 0.03},
        ]
    )
    tier_board = evaluate_capital_tier_execution({"100w": (exec_100w, daily_100w)})
    gate = summarize_capital_tier_gate(tier_board, required_tiers=("100w",))

    good_row = gate[gate["strategy_id"] == "good_s"].iloc[0]
    bad_row = gate[gate["strategy_id"] == "bad_lot_s"].iloc[0]
    assert bool(good_row["capital_tier_passed"]) is True
    assert bool(bad_row["capital_tier_passed"]) is False
    assert "lot_too_small_rate_exceeded" in str(bad_row["reason"])
    assert "capital_usage_below_floor" in str(bad_row["reason"])

    # Verify decision_table honors capital_tier_board without breaking existing callers
    strategy_board = pd.DataFrame(
        [
            {"strategy_id": "bad_lot_s", "strategy_version": "v1", "scenario_id": "base", "sharpe": 1.2, "max_drawdown": -0.05},
        ]
    )
    period_board = pd.DataFrame(
        [
            {"strategy_id": "bad_lot_s", "strategy_version": "v1", "scenario_id": "base", "period_label": "oos", "n_days": 120, "mean": 0.001, "sharpe": 1.2, "max_drawdown": -0.05, "active_days": 80},
        ]
    )
    engineering = pd.DataFrame(
        [{"strategy_id": "bad_lot_s", "strategy_version": "v1", "engineering_status": "PASS", "data_status": "PASS", "trial_census_status": "PASS"}]
    )
    dec = decision_table(
        strategy_board,
        period_board,
        engineering,
        "base",
        capital_tier_board=gate,
    )
    assert "capital_tier_execution_failed" in str(dec.iloc[0]["decision_reason"])


def test_p0_dropin_profile_registry_decouples_config_py(tmp_path: Path) -> None:
    test_pid = "_unit_test_dropin_profile_v1"
    try:
        @register_profile(test_pid, overwrite=True)
        def _build_test_profile(project_root: Path) -> dict[str, object]:
            return {
                "run": {"run_id": test_pid, "start": "2025-01-01", "end": None},
                "strategies": {},
                "execution": {},
            }

        assert test_pid in config_plugin.profile_ids()
        resolved = config_plugin.run_config(test_pid, project_root=tmp_path)
        assert resolved.run_id == test_pid
    finally:
        assert unregister_profile(test_pid) is True
        assert test_pid not in config_plugin.profile_ids()


def test_p1_pit_event_validation_and_unbuyable_t1_flag() -> None:
    assert SEASONAL_EVENT_MONTHS == frozenset({1, 4, 7, 8, 10})
    assert board_price_limit("sh.600519", "2026-01-15") == pytest.approx(0.10)
    assert board_price_limit("sh.688001", "2026-01-15") == pytest.approx(0.20)
    assert board_price_limit("sz.300750", "2026-01-15") == pytest.approx(0.20)
    assert board_price_limit("sz.300750", "2020-01-15") == pytest.approx(0.10)

    # Valid statutory filing vs look-ahead vs retroactive vendor overwrite
    assert validate_pit_ann_date("2026-04-20", "2025-12-31") is True
    assert validate_pit_ann_date("2025-12-01", "2025-12-31") is False
    assert validate_pit_ann_date("2026-10-15", "2025-12-31", max_lag_days=180) is False

    events = pd.DataFrame(
        [
            {"stock_code": "sh.600000", "ann_date": "2026-04-18", "end_date": "2025-12-31"},  # Sat -> Mon 2026-04-20
            {"stock_code": "sh.600001", "ann_date": "2026-11-30", "end_date": "2025-12-31"},  # Overwrite > 180d -> dropped
        ]
    )
    trade_dates = pd.to_datetime(["2026-04-17", "2026-04-20", "2026-04-21"])
    aligned = align_pit_event_to_trade_date(events, trade_dates)
    assert len(aligned) == 1
    assert aligned.iloc[0]["stock_code"] == "sh.600000"
    assert pd.Timestamp(aligned.iloc[0]["reaction_trade_date"]) == pd.Timestamp("2026-04-20")

    bars = pd.DataFrame(
        [
            {"stock_code": "sh.600000", "trade_date": "2026-04-21", "open": 11.0, "high": 11.0, "low": 11.0, "pre_close": 10.0, "volume": 1000},  # 10% one-word limit-up
            {"stock_code": "sh.600001", "trade_date": "2026-04-21", "open": 10.2, "high": 10.5, "low": 10.1, "pre_close": 10.0, "volume": 1000},  # Normal buyable
            {"stock_code": "sz.300750", "trade_date": "2026-04-21", "open": 10.0, "high": 10.0, "low": 10.0, "pre_close": 10.0, "volume": 0},     # Suspended
        ]
    )
    flags = compute_unbuyable_t1_flag(bars)
    assert flags.tolist() == [True, False, True]


def test_p1_forensics_gate_strict_pit_veto_and_reduce() -> None:
    assert encode_gate_action("veto") == GATE_ACTION_TO_CODE["VETO"]
    forensics = pd.DataFrame(
        [
            {"stock_code": "sh.600000", "ann_date": "2026-04-10", "gate_action": "VETO"},
            {"stock_code": "sh.600001", "ann_date": "2026-04-10", "gate_action": "REDUCE"},
            {"stock_code": "sh.600002", "ann_date": "2026-04-25", "gate_action": "VETO"},  # Future ann_date -> must NOT leak on 2026-04-20
        ]
    )
    pit = filter_pit_forensics(forensics, "2026-04-20")
    assert set(pit["stock_code"]) == {"sh.600000", "sh.600001"}

    signals = pd.DataFrame(
        [
            {"strategy_id": "s1", "signal_date": "2026-04-20", "stock_code": "sh.600000", "weight": 0.40},
            {"strategy_id": "s1", "signal_date": "2026-04-20", "stock_code": "sh.600001", "weight": 0.40},
            {"strategy_id": "s1", "signal_date": "2026-04-20", "stock_code": "sh.600002", "weight": 0.20},
        ]
    )
    filtered, summary = apply_forensics_gate(signals, forensics, reduce_multiplier=0.5, drop_veto=True, renorm_weights=True)
    assert summary["vetoed_count"] == 1
    assert summary["reduced_count"] == 1
    assert set(filtered["stock_code"]) == {"sh.600001", "sh.600002"}
    assert float(filtered["weight"].sum()) == pytest.approx(1.0)
    # 0.40 * 0.5 = 0.20 vs 0.20 -> equal weights 0.5 / 0.5 after renorm
    assert filtered.loc[filtered["stock_code"] == "sh.600001", "weight"].iloc[0] == pytest.approx(0.5)


def test_p2_monitoring_suite_slippage_decay_poison_and_brinson() -> None:
    # 1. SlippageMonitor
    fills = pd.DataFrame(
        [
            {"strategy_id": "s1", "side": "buy", "ref_price": 100.0, "paper_fill_price": 100.20},   # +20 bps adverse
            {"strategy_id": "s1", "side": "sell", "ref_price": 100.0, "paper_fill_price": 99.80},   # +20 bps adverse
            {"strategy_id": "s2", "side": "buy", "ref_price": 100.0, "paper_fill_price": 100.05},   # +5 bps adverse
        ]
    )
    slip = SlippageMonitor(budget_bps=15.0).evaluate(fills)
    s1 = slip[slip["strategy_id"] == "s1"].iloc[0]
    s2 = slip[slip["strategy_id"] == "s2"].iloc[0]
    assert float(s1["mean_bps"]) == pytest.approx(20.0)
    assert bool(s1["budget_breached"]) is True
    assert bool(s2["budget_breached"]) is False

    # 2. DecayAlert
    ic_ok = pd.Series([0.04] * 30)
    ic_bad = pd.Series([0.04] * 15 + [-0.02] * 25)
    assert DecayAlert().evaluate(ic_ok)["status"] == "OK"
    assert DecayAlert().evaluate(ic_bad)["status"] == "CRITICAL"

    # 3. PoisonGuard
    pg = PoisonGuard().evaluate(
        ic_series=pd.Series([-0.02] * 25),
        corr_series=pd.Series([0.88] * 25),
        turnover_series=pd.Series([0.5] * 25),
    )
    assert pg["poisoned"] is True
    assert set(pg["triggered_axes"]) == {"ic_collapse", "correlation_spike"}

    # 4. BrinsonAttribution exact additive identity
    sectors = pd.DataFrame(
        [
            {"industry": "Tech", "portfolio_weight": 0.60, "benchmark_weight": 0.40, "portfolio_return": 0.10, "benchmark_return": 0.08},
            {"industry": "Banks", "portfolio_weight": 0.40, "benchmark_weight": 0.60, "portfolio_return": 0.04, "benchmark_return": 0.02},
        ]
    )
    per_sec, totals = BrinsonAttribution.decompose(sectors)
    assert len(per_sec) == 2
    assert (
        totals["allocation_effect"] + totals["selection_effect"] + totals["interaction_effect"]
    ) == pytest.approx(totals["total_active_return"])
    assert totals["total_active_return"] == pytest.approx(0.076 - 0.044)
