"""Tests for risk.py — validate_risk_budget, write_risk_budget_violations.

Item 1b — Risk Budget Executor.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

_HERE = Path(__file__).resolve().parent.parent
from short_alpha_admission.execution.risk import validate_risk_budget, write_risk_budget_violations


# ── Fixtures ─────────────────────────────────────────────────────────────

@pytest.fixture
def mock_specs():
    """Two RuntimeSpec-like objects with different risk budgets."""
    class MockSpec:
        def __init__(self, sid, max_single, max_ind):
            self.strategy_id = sid
            self.max_portfolio_weight = 0.25
            self.max_single_name_weight = max_single
            self.max_industry_weight = max_ind

    return [
        MockSpec("strat_a", 0.05, 0.15),
        MockSpec("strat_b", 0.03, 0.10),
    ]


@pytest.fixture
def holdings_single_violations():
    """Holdings DataFrame where strat_a has single-name weight violations."""
    np.random.seed(42)
    trade_date = pd.Timestamp("2025-01-15")
    rows = []
    # strat_a: single-name max is 0.05, but has a name at 0.08
    for i, w in enumerate([0.04, 0.08, 0.03, 0.02, 0.01]):
        rows.append({
            "strategy_id": "strat_a",
            "stock_code": f"sz.00000{i}",
            "weight": w,
            "trade_date": trade_date,
            "industry": "finance" if i < 2 else "tech",
        })
    # strat_b: all within limits
    for i, w in enumerate([0.02, 0.025, 0.015, 0.01]):
        rows.append({
            "strategy_id": "strat_b",
            "stock_code": f"sh.60000{i}",
            "weight": w,
            "trade_date": trade_date,
            "industry": "manufacturing" if i < 2 else "energy",
        })
    return pd.DataFrame(rows)


@pytest.fixture
def holdings_industry_violations():
    """Holdings where strat_a has industry weight violations."""
    trade_date = pd.Timestamp("2025-01-15")
    rows = []
    # finance weights sum > 0.15
    for i, w in enumerate([0.06, 0.05, 0.07]):
        rows.append({
            "strategy_id": "strat_a",
            "stock_code": f"sz.00001{i}",
            "weight": w,
            "trade_date": trade_date,
            "industry": "finance",
        })
    for i, w in enumerate([0.02, 0.01]):
        rows.append({
            "strategy_id": "strat_a",
            "stock_code": f"sz.00002{i}",
            "weight": w,
            "trade_date": trade_date,
            "industry": "tech",
        })
    return pd.DataFrame(rows)


@pytest.fixture
def holdings_no_violations():
    """Holdings where no strategy exceeds risk budgets."""
    trade_date = pd.Timestamp("2025-01-15")
    rows = []
    for i, w in enumerate([0.04, 0.02, 0.03]):
        rows.append({
            "strategy_id": "strat_a",
            "stock_code": f"sz.00001{i}",
            "weight": w,
            "trade_date": trade_date,
            "industry": "finance",
        })
    for i, w in enumerate([0.02, 0.01]):
        rows.append({
            "strategy_id": "strat_b",
            "stock_code": f"sh.60001{i}",
            "weight": w,
            "trade_date": trade_date,
            "industry": "energy",
        })
    return pd.DataFrame(rows)


# ── Tests: validate_risk_budget ──────────────────────────────────────────

class TestValidateRiskBudget:
    """validate_risk_budget() — per-strategy risk budget enforcement."""

    def test_single_name_violations_detected(self, holdings_single_violations, mock_specs):
        violations = validate_risk_budget(
            holdings_single_violations, mock_specs,
            pd.Timestamp("2025-01-15"),
        )
        assert "strat_a" in violations
        assert any("single_name_weight" in v for v in violations["strat_a"])
        assert "strat_b" not in violations or not violations["strat_b"]

    def test_single_name_limit_aggregates_same_day_tranches(self, mock_specs):
        trade_date = pd.Timestamp("2025-01-15")
        holdings = pd.DataFrame([
            {"strategy_id": "strat_a", "stock_code": "sz.000001", "weight": 0.03,
             "trade_date": trade_date, "industry": "finance"},
            {"strategy_id": "strat_a", "stock_code": "sz.000001", "weight": 0.03,
             "trade_date": trade_date, "industry": "finance"},
        ])

        violations = validate_risk_budget(holdings, mock_specs, trade_date)

        assert any(
            "single_name_weight=0.0600" in item
            for item in violations["strat_a"]
        )

    def test_industry_violations_detected(self, holdings_industry_violations, mock_specs):
        violations = validate_risk_budget(
            holdings_industry_violations, mock_specs,
            pd.Timestamp("2025-01-15"),
        )
        assert "strat_a" in violations
        assert any("industry" in v.lower() for v in violations["strat_a"])

    def test_no_violations(self, holdings_no_violations, mock_specs):
        violations = validate_risk_budget(
            holdings_no_violations, mock_specs,
            pd.Timestamp("2025-01-15"),
        )
        assert not violations

    def test_empty_holdings(self, mock_specs):
        violations = validate_risk_budget(
            pd.DataFrame(), mock_specs,
            pd.Timestamp("2025-01-15"),
        )
        assert not violations

    def test_wrong_trade_date(self, holdings_single_violations, mock_specs):
        """No violations when filtering for a different date."""
        violations = validate_risk_budget(
            holdings_single_violations, mock_specs,
            pd.Timestamp("2025-01-01"),  # not in holdings
        )
        assert not violations

    def test_no_industry_column(self, mock_specs):
        """Missing industry evidence must fail closed."""
        trade_date = pd.Timestamp("2025-01-15")
        holdings = pd.DataFrame({
            "strategy_id": ["strat_a", "strat_a"],
            "stock_code": ["sz.000001", "sz.000002"],
            "weight": [0.10, 0.07],  # would violate if industry checked
            "trade_date": [trade_date, trade_date],
        })
        violations = validate_risk_budget(holdings, mock_specs, trade_date)
        assert "strat_a" in violations
        assert any(
            "industry_weight_unverifiable" in item for item in violations["strat_a"]
        )

    def test_industry_weights_are_checked_per_day(self, mock_specs):
        holdings = pd.DataFrame([
            {"strategy_id": "strat_a", "stock_code": "sz.000001", "weight": 0.04,
             "trade_date": pd.Timestamp("2025-01-15"), "industry": "tech"},
            {"strategy_id": "strat_a", "stock_code": "sz.000002", "weight": 0.04,
             "trade_date": pd.Timestamp("2025-01-15"), "industry": "tech"},
            {"strategy_id": "strat_a", "stock_code": "sz.000001", "weight": 0.04,
             "trade_date": pd.Timestamp("2025-01-16"), "industry": "tech"},
            {"strategy_id": "strat_a", "stock_code": "sz.000002", "weight": 0.04,
             "trade_date": pd.Timestamp("2025-01-16"), "industry": "tech"},
        ])

        violations = validate_risk_budget(holdings, mock_specs)

        assert not violations

    def test_missing_spec_skipped(self, holdings_no_violations):
        """Unknown strategy IDs (no matching spec) are skipped."""
        violations = validate_risk_budget(
            holdings_no_violations, [],
            pd.Timestamp("2025-01-15"),
        )
        assert not violations

    def test_all_dates_and_portfolio_cap_are_checked(self, mock_specs):
        holdings = pd.DataFrame([
            {"strategy_id": "strat_a", "stock_code": "sz.000001", "weight": 0.20,
             "trade_date": pd.Timestamp("2025-01-15"), "industry": "tech"},
            {"strategy_id": "strat_a", "stock_code": "sz.000002", "weight": 0.10,
             "trade_date": pd.Timestamp("2025-01-15"), "industry": "energy"},
            {"strategy_id": "strat_a", "stock_code": "sz.000003", "weight": 0.10,
             "trade_date": pd.Timestamp("2025-01-16"), "industry": "energy"},
        ])
        violations = validate_risk_budget(holdings, mock_specs)
        assert "strat_a" in violations
        assert any("portfolio_weight" in value and "2025-01-15" in value
                   for value in violations["strat_a"])


# ── Tests: write_risk_budget_violations ──────────────────────────────────

class TestWriteRiskBudgetViolations:
    """write_risk_budget_violations() — JSON output."""

    def test_writes_violations_json(self):
        violations = {
            "strat_a": ["single_name_weight=0.0800 > max=0.0500"],
        }
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            out_path = f.name
        write_risk_budget_violations(violations, out_path)
        with open(out_path, encoding="utf-8") as f:
            data = json.load(f)
        assert data["schema_version"] == "risk_budget_violations/1.0"
        assert len(data["violations"]) == 1
        assert data["violations"][0]["strategy_id"] == "strat_a"
        assert data["violations"][0]["violation"] == "single_name_weight=0.0800 > max=0.0500"
        Path(out_path).unlink(missing_ok=True)

    def test_empty_violations_writes_empty_array(self):
        violations = {}
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            out_path = f.name
        write_risk_budget_violations(violations, out_path)
        with open(out_path, encoding="utf-8") as f:
            data = json.load(f)
        assert data["violations"] == []
        Path(out_path).unlink(missing_ok=True)
