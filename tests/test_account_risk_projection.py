from __future__ import annotations

import pandas as pd
import pytest

from short_alpha_admission.execution.risk import project_account_intents


def test_duplicate_names_are_merged_before_single_name_cap() -> None:
    signals = pd.DataFrame({
        "strategy_id": ["a", "b", "b"],
        "stock_code": ["000001.SZ", "000001.SZ", "000002.SZ"],
        "signal_date": ["2026-09-08"] * 3,
        "target_weight": [0.5, 0.5, 0.5],
        "industry": ["bank", "bank", "tech"],
    })
    projected, summary = project_account_intents(
        signals, {"a": 0.4, "b": 0.4},
        max_total_weight=0.8, max_single_name_weight=0.25,
        max_industry_weight=0.30,
    )
    by_name = projected.groupby("stock_code")["feasible_portfolio_weight"].sum()
    assert by_name["000001.SZ"] == pytest.approx(0.25)
    assert by_name["000002.SZ"] == pytest.approx(0.20)
    assert projected.loc[projected.stock_code.eq("000001.SZ"), "risk_reason_codes"].str.contains("SINGLE_NAME_CAP").all()
    assert summary.loc[0, "feasible_weight"] == pytest.approx(0.45)
    assert summary.loc[0, "cash_weight"] == pytest.approx(0.55)


def test_projection_never_redistributes_clipped_weight() -> None:
    signals = pd.DataFrame({
        "strategy_id": ["a", "b"],
        "stock_code": ["x", "y"],
        "signal_date": ["2026-09-08"] * 2,
        "target_weight": [1.0, 1.0],
    })
    projected, _ = project_account_intents(
        signals, {"a": 0.6, "b": 0.6},
        max_total_weight=0.7, max_single_name_weight=0.5,
    )
    assert projected["feasible_portfolio_weight"].sum() == pytest.approx(0.7)
    assert (projected["feasible_portfolio_weight"] <= projected["requested_portfolio_weight"]).all()


def test_industry_cap_fails_closed_without_pit_classification() -> None:
    signals = pd.DataFrame({
        "strategy_id": ["a"], "stock_code": ["x"],
        "signal_date": ["2026-09-08"], "target_weight": [0.1],
    })
    with pytest.raises(ValueError, match="point-in-time industry"):
        project_account_intents(
            signals, {"a": 0.5}, max_total_weight=1.0,
            max_single_name_weight=0.2, max_industry_weight=0.3,
        )


def test_industry_cap_is_applied_after_name_netting() -> None:
    signals = pd.DataFrame({
        "strategy_id": ["a", "b"], "stock_code": ["x", "y"],
        "signal_date": ["2026-09-08"] * 2, "target_weight": [1.0, 1.0],
        "industry": ["tech", "tech"],
    })
    projected, summary = project_account_intents(
        signals, {"a": 0.2, "b": 0.2}, max_total_weight=1.0,
        max_single_name_weight=0.3, max_industry_weight=0.25,
    )
    assert projected["feasible_portfolio_weight"].sum() == pytest.approx(0.25)
    assert projected["risk_reason_codes"].str.contains("INDUSTRY_CAP").all()
    assert summary.loc[0, "industry_breach_count"] == 1
