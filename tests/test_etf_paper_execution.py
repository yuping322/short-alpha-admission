"""Unit tests for fail-closed SAA ETF budget scaling, ADR-0001 feasibility, and netted delta orders."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.etf.defense import CASH, Market
from short_alpha_admission.etf.execution import (
    REASON_ADV_PARTICIPATION_CAPPED,
    REASON_INVALID_PRICE,
    REASON_LOW_LIQUIDITY_ADV20,
    REASON_MISSING_MARKET_DATA,
    REASON_OVERSEAS_PREMIUM_MISSING,
    REASON_POLICY_BLOCKED,
    REASON_PREMIUM_TOO_HIGH,
    REASON_SUSPENDED,
    SCHEMA_ETF_TARGET,
    combine_stock_and_etf_portfolio_summary,
    plan_etf_netted_delta_orders,
    project_etf_feasibility,
    scale_etf_targets_by_budget,
)


def _sample_etf_targets() -> pd.DataFrame:
    """Two monthly no-equity ETF sleeves following exact saa_etf_target/1.0 schema."""
    rows = [
        # Strategy A: 25% Gold, 45% 10Y Treasury, 20% Reserve ETF, 10% explicit CASH
        ("etf_defense_momentum_no_equity", "1.0.0", "monthly", "2026-11-30", "2026-12-01", "518880.SH", 0.25),
        ("etf_defense_momentum_no_equity", "1.0.0", "monthly", "2026-11-30", "2026-12-01", "511010.SH", 0.45),
        ("etf_defense_momentum_no_equity", "1.0.0", "monthly", "2026-11-30", "2026-12-01", "511880.SH", 0.20),
        ("etf_defense_momentum_no_equity", "1.0.0", "monthly", "2026-11-30", "2026-12-01", CASH, 0.10),
        # Strategy B: 20% Gold (overlap!), 30% 30Y Treasury, 50% Reserve ETF
        ("etf_defense_risk_parity_no_equity", "1.0.0", "monthly", "2026-11-30", "2026-12-01", "518880.SH", 0.20),
        ("etf_defense_risk_parity_no_equity", "1.0.0", "monthly", "2026-11-30", "2026-12-01", "511090.SH", 0.30),
        ("etf_defense_risk_parity_no_equity", "1.0.0", "monthly", "2026-11-30", "2026-12-01", "511880.SH", 0.50),
    ]
    df = pd.DataFrame(
        rows,
        columns=[
            "strategy_id",
            "strategy_version",
            "cadence",
            "signal_date",
            "effective_date",
            "security_code",
            "target_weight",
        ],
    )
    df["signal_date"] = pd.to_datetime(df["signal_date"])
    df["effective_date"] = pd.to_datetime(df["effective_date"])
    df["decision_at"] = (df["signal_date"] + pd.Timedelta(hours=20)).dt.tz_localize("Asia/Shanghai")
    df["effective_from"] = (df["effective_date"] + pd.Timedelta(hours=9, minutes=30)).dt.tz_localize("Asia/Shanghai")
    df["known_at"] = df["decision_at"]
    df["schema_version"] = SCHEMA_ETF_TARGET
    return df


def test_scale_etf_targets_merges_sleeves_and_separates_cash() -> None:
    targets = _sample_etf_targets()
    allocs = {
        "etf_defense_momentum_no_equity": 0.12,
        "etf_defense_risk_parity_no_equity": 0.08,
    }
    # Effective date 2026-12-04 picks latest snapshot <= 2026-12-04 (2026-12-01)
    scaled = scale_etf_targets_by_budget(targets, allocs, effective_date="2026-12-04")

    assert scaled.etf_budget == pytest.approx(0.20)
    # Explicit CASH = 0.10 * 0.12 = 0.012
    assert scaled.cash_weight == pytest.approx(0.012)
    assert CASH not in set(scaled.tradable_targets["security_code"])

    by_code = scaled.tradable_targets.set_index("security_code")
    # 518880.SH merged: 0.25*0.12 + 0.20*0.08 = 0.030 + 0.016 = 0.046
    assert by_code.loc["518880.SH", "requested_weight"] == pytest.approx(0.046)
    assert by_code.loc["518880.SH", "contributing_strategy_count"] == 2
    # 511010.SH: 0.45*0.12 = 0.054
    assert by_code.loc["511010.SH", "requested_weight"] == pytest.approx(0.054)
    # 511090.SH: 0.30*0.08 = 0.024
    assert by_code.loc["511090.SH", "requested_weight"] == pytest.approx(0.024)
    # 511880.SH merged: 0.20*0.12 + 0.50*0.08 = 0.024 + 0.040 = 0.064
    assert by_code.loc["511880.SH", "requested_weight"] == pytest.approx(0.064)
    assert float(by_code["requested_weight"].sum()) + scaled.cash_weight == pytest.approx(0.20)


def test_scale_etf_targets_fail_closed_validations() -> None:
    targets = _sample_etf_targets()

    # Weights not summing to 1.0 must fail closed
    broken = targets.copy()
    broken.loc[0, "target_weight"] = 0.50
    with pytest.raises(ValueError, match="sum to"):
        scale_etf_targets_by_budget(
            broken,
            {"etf_defense_momentum_no_equity": 0.15},
            effective_date="2026-12-01",
        )

    # Missing strategy must fail closed
    with pytest.raises(ValueError, match="missing ETF targets"):
        scale_etf_targets_by_budget(
            targets,
            {"nonexistent_etf_strategy": 0.10},
            effective_date="2026-12-01",
        )

    # Ambiguous cadences without explicit cadence filter must fail closed
    biweekly = targets[targets["strategy_id"] == "etf_defense_momentum_no_equity"].copy()
    biweekly["cadence"] = "biweekly"
    both = pd.concat([targets, biweekly], ignore_index=True)
    with pytest.raises(ValueError, match="ambiguous cadences"):
        scale_etf_targets_by_budget(
            both,
            {"etf_defense_momentum_no_equity": 0.15},
            effective_date="2026-12-01",
        )
    # Passing cadence resolves ambiguity cleanly
    ok = scale_etf_targets_by_budget(
        both,
        {"etf_defense_momentum_no_equity": 0.15},
        effective_date="2026-12-01",
        cadence="monthly",
    )
    assert ok.etf_budget == pytest.approx(0.15)

    # Effective date before any snapshot must fail closed
    with pytest.raises(ValueError, match="no ETF target snapshot"):
        scale_etf_targets_by_budget(
            targets,
            {"etf_defense_momentum_no_equity": 0.15},
            effective_date="2026-11-15",
        )

    # Unsupported schema_version must fail closed
    bad_schema = targets.copy()
    bad_schema["schema_version"] = "saa_etf_target/9.9"
    with pytest.raises(ValueError, match="unsupported etf_targets schema_version"):
        scale_etf_targets_by_budget(
            bad_schema,
            {"etf_defense_momentum_no_equity": 0.15},
            effective_date="2026-12-01",
        )


def test_project_etf_feasibility_falls_back_strictly_to_cash_adr0001() -> None:
    scaled = scale_etf_targets_by_budget(
        _sample_etf_targets(),
        {"etf_defense_momentum_no_equity": 0.20},
        effective_date="2026-12-01",
    )
    # Requested weights: 518880.SH=0.05, 511010.SH=0.09, 511880.SH=0.04, explicit CASH=0.02
    market_snapshot = {
        "518880.SH": {"price": 6.12, "adv20_cny": 800_000_000.0, "is_suspended": False},
        # 511010.SH fails ADV floor (< 50M CNY) -> must be blocked to CASH, NOT redistributed to 518880.SH!
        "511010.SH": {"price": 115.20, "adv20_cny": 20_000_000.0, "is_suspended": False},
        # 511880.SH suspended -> must be blocked to CASH
        "511880.SH": {"price": 100.02, "adv20_cny": 5_000_000_000.0, "is_suspended": True},
    }
    feas = project_etf_feasibility(scaled, market_snapshot, min_adv20_cny=50_000_000.0)

    by_code = feas.targets.set_index("security_code")
    # 518880.SH MUST remain exactly 0.05 (zero re-allocation from blocked ETFs!)
    assert by_code.loc["518880.SH", "feasible_weight"] == pytest.approx(0.05)
    assert by_code.loc["518880.SH", "status"] == "FEASIBLE"
    assert by_code.loc["518880.SH", "reason_codes"] == ""

    assert by_code.loc["511010.SH", "feasible_weight"] == 0.0
    assert by_code.loc["511010.SH", "status"] == "BLOCKED"
    assert REASON_LOW_LIQUIDITY_ADV20 in by_code.loc["511010.SH", "reason_codes"]

    assert by_code.loc["511880.SH", "feasible_weight"] == 0.0
    assert by_code.loc["511880.SH", "status"] == "BLOCKED"
    assert REASON_SUSPENDED in by_code.loc["511880.SH", "reason_codes"]

    assert feas.invested_weight == pytest.approx(0.05)
    assert feas.explicit_cash_weight == pytest.approx(0.02)
    assert feas.fallback_cash_weight == pytest.approx(0.13)
    assert feas.total_cash_weight == pytest.approx(0.15)
    assert feas.invested_weight + feas.total_cash_weight == pytest.approx(0.20)
    assert feas.blocked_count == 2


def test_project_etf_feasibility_premium_adv_cap_and_missing_data() -> None:
    df_scaled = pd.DataFrame(
        [
            ("2026-12-01", "513100.SH", 0.04),  # overseas: premium > 3%
            ("2026-12-01", "513500.SH", 0.04),  # overseas: missing premium -> fail closed
            ("2026-12-01", "518880.SH", 0.08),  # domestic: ADV participation capped
            ("2026-12-01", "511090.SH", 0.04),  # missing from market snapshot -> fail closed
        ],
        columns=["effective_date", "security_code", "requested_weight"],
    )
    market_df = pd.DataFrame(
        [
            # 513100.SH has 4.5% premium -> blocked
            ("2026-12-01", "513100.SH", 1.85, 500_000_000.0, 0.045, False, True),
            # 513500.SH has NaN premium (overseas) -> fail closed blocked
            ("2026-12-01", "513500.SH", 1.62, 400_000_000.0, np.nan, False, True),
            # 518880.SH ADV = 100M, 5% participation = 5M; on 100M capital -> max weight = 5% (capped from 8%)
            ("2026-12-01", "518880.SH", 6.10, 100_000_000.0, np.nan, False, True),
        ],
        columns=["trade_date", "security_code", "close", "adv20_cny", "premium", "is_suspended", "policy_allowed"],
    )
    feas = project_etf_feasibility(
        df_scaled,
        market_df,
        max_adv_participation=0.05,
        min_adv20_cny=50_000_000.0,
        max_premium=0.03,
        capital_base_cny=100_000_000.0,
    )
    by_code = feas.targets.set_index("security_code")
    assert REASON_PREMIUM_TOO_HIGH in by_code.loc["513100.SH", "reason_codes"]
    assert by_code.loc["513100.SH", "feasible_weight"] == 0.0
    assert REASON_OVERSEAS_PREMIUM_MISSING in by_code.loc["513500.SH", "reason_codes"]
    assert by_code.loc["513500.SH", "feasible_weight"] == 0.0
    assert REASON_MISSING_MARKET_DATA in by_code.loc["511090.SH", "reason_codes"]
    assert by_code.loc["511090.SH", "feasible_weight"] == 0.0

    # 518880.SH capped from 0.08 -> 0.05; 0.03 goes to fallback CASH
    assert by_code.loc["518880.SH", "status"] == "CAPPED"
    assert REASON_ADV_PARTICIPATION_CAPPED in by_code.loc["518880.SH", "reason_codes"]
    assert by_code.loc["518880.SH", "feasible_weight"] == pytest.approx(0.05)
    assert feas.capped_count == 1
    assert feas.blocked_count == 3
    assert feas.invested_weight == pytest.approx(0.05)
    assert feas.fallback_cash_weight == pytest.approx(0.15)


def test_project_etf_feasibility_with_market_object() -> None:
    days = pd.bdate_range("2026-10-01", periods=25)
    codes = ["518880.SH", "511010.SH"]
    opens = pd.DataFrame(10.0, index=days, columns=codes)
    closes = pd.DataFrame(10.0, index=days, columns=codes)
    amount = pd.DataFrame(120_000_000.0, index=days, columns=codes)
    premium = pd.DataFrame(np.nan, index=days, columns=codes)
    # Suspend 511010.SH on final execution day (NaN open)
    opens.loc[days[-1], "511010.SH"] = np.nan
    market = Market(opens=opens, closes=closes, amount=amount, premium=premium, benchmarks=closes)

    scaled = pd.DataFrame(
        [(days[-1], "518880.SH", 0.10), (days[-1], "511010.SH", 0.10)],
        columns=["effective_date", "security_code", "requested_weight"],
    )
    feas = project_etf_feasibility(scaled, market, effective_date=days[-1])
    by_code = feas.targets.set_index("security_code")
    assert by_code.loc["518880.SH", "feasible_weight"] == pytest.approx(0.10)
    assert by_code.loc["511010.SH", "feasible_weight"] == 0.0
    assert REASON_SUSPENDED in by_code.loc["511010.SH", "reason_codes"]
    assert REASON_INVALID_PRICE in by_code.loc["511010.SH", "reason_codes"]


def test_project_etf_feasibility_respects_policy_blocked() -> None:
    scaled = pd.DataFrame(
        [("2026-12-01", "510300.SH", 0.10)],
        columns=["effective_date", "security_code", "requested_weight"],
    )
    elig = pd.DataFrame(
        [("2026-11-30", "510300.SH", 2_000_000_000.0, np.nan, True, True, True, False)],
        columns=[
            "signal_date",
            "security_code",
            "adv_cny",
            "premium_guard",
            "history_ok",
            "liquidity_ok",
            "available",
            "policy_allowed",
        ],
    )
    feas = project_etf_feasibility(scaled, elig, effective_date="2026-12-01")
    assert feas.invested_weight == 0.0
    assert feas.fallback_cash_weight == pytest.approx(0.10)
    assert REASON_POLICY_BLOCKED in feas.targets.iloc[0]["reason_codes"]


def test_plan_etf_netted_delta_orders_board_lot_and_zero_wash_trades() -> None:
    feas_df = pd.DataFrame(
        [
            ("2026-12-04", "518880.SH", 0.06),    # BUY delta (held 0.02 -> target 0.06)
            ("2026-12-04", "511010.SH", 0.02),    # SELL partial (held 0.05 -> target 0.02)
            ("2026-12-04", "511880.SH", 0.05),    # HOLD (same shares)
            ("2026-12-04", "511090.SH", 0.0001),  # LOT_TOO_SMALL (100 CNY < 100 * 115 CNY)
        ],
        columns=["effective_date", "security_code", "feasible_weight"],
    )
    current_holdings = pd.DataFrame(
        [
            ("518880.SH", 0.02, 3_300),
            ("511010.SH", 0.05, 400),
            ("511880.SH", 0.05, 500),
            ("511360.SH", 0.01, 150),  # Full liquidation of odd-lot holding (not in targets)
        ],
        columns=["security_code", "portfolio_weight", "shares"],
    )
    prices = {
        "518880.SH": 6.00,    # target 60k -> 10,000 sh; current 3,300 -> BUY 6,700
        "511010.SH": 115.00,  # target 20k -> floor(173.9/100)*100 = 100 sh; current 400 -> SELL 300
        "511880.SH": 100.00,  # target 50k -> 500 sh; current 500 -> HOLD
        "511090.SH": 115.00,  # target 100 CNY -> 0 sh; current 0 -> LOT_TOO_SMALL
        "511360.SH": 102.00,  # target 0 -> SELL full 150 sh
    }
    orders = plan_etf_netted_delta_orders(
        feas_df,
        current_holdings,
        capital_base_cny=1_000_000.0,
        reference_prices=prices,
        lot_size=100,
    )

    # Zero wash trades: every security_code appears exactly once
    assert orders["security_code"].is_unique
    by_code = orders.set_index("security_code")

    assert by_code.loc["518880.SH", "action"] == "BUY"
    assert by_code.loc["518880.SH", "delta_shares"] == pytest.approx(6_700.0)
    assert by_code.loc["518880.SH", "order_shares"] % 100 == 0

    assert by_code.loc["511010.SH", "action"] == "SELL"
    assert by_code.loc["511010.SH", "delta_shares"] == pytest.approx(-300.0)
    assert by_code.loc["511010.SH", "order_shares"] % 100 == 0

    assert by_code.loc["511880.SH", "action"] == "HOLD"
    assert by_code.loc["511880.SH", "order_shares"] == pytest.approx(0.0)

    assert by_code.loc["511090.SH", "action"] == "LOT_TOO_SMALL"
    assert by_code.loc["511090.SH", "target_shares"] == pytest.approx(0.0)

    assert by_code.loc["511360.SH", "action"] == "SELL"
    assert by_code.loc["511360.SH", "delta_shares"] == pytest.approx(-150.0)

    # Fail closed if a required reference price is missing
    with pytest.raises(ValueError, match="missing or invalid reference price"):
        plan_etf_netted_delta_orders(
            feas_df,
            None,
            capital_base_cny=1_000_000.0,
            reference_prices={"518880.SH": 6.0},
        )


def test_combine_stock_and_etf_portfolio_summary_reconciles_to_unity() -> None:
    stock_targets = pd.DataFrame(
        [("sh.600000", 0.20), ("sz.000001", 0.18)],
        columns=["stock_code", "feasible_weight"],
    )
    scaled = scale_etf_targets_by_budget(
        _sample_etf_targets(),
        {"etf_defense_momentum_no_equity": 0.20},
        effective_date="2026-12-01",
    )
    # Block 511010.SH (0.09) -> fallback cash; 518880.SH (0.05) + 511880.SH (0.04) = 0.09 invested; explicit cash = 0.02
    feas = project_etf_feasibility(
        scaled,
        {
            "518880.SH": {"price": 6.1, "adv20_cny": 5e8},
            "511010.SH": {"price": 115.0, "adv20_cny": 1e7},
            "511880.SH": {"price": 100.0, "adv20_cny": 5e9},
        },
    )
    summary = combine_stock_and_etf_portfolio_summary(
        stock_targets,
        feas,
        stock_budget=0.45,
        etf_budget=0.20,
    )

    assert summary["ledger_balanced"] is True
    assert summary["stock_invested"] == pytest.approx(0.38)
    assert summary["etf_invested"] == pytest.approx(0.09)
    assert summary["total_invested"] == pytest.approx(0.47)
    assert summary["total_cash"] == pytest.approx(0.53)
    assert summary["stock_invested"] + summary["etf_invested"] + summary["total_cash"] == pytest.approx(1.0)
    assert summary["etf_money_market_etf_weight"] == pytest.approx(0.04)

    cash = summary["cash_decomposition"]
    assert cash["stock_unallocated_cash"] == pytest.approx(0.07)
    assert cash["etf_reserve_cash"] == pytest.approx(0.11)
    assert cash["etf_explicit_cash"] == pytest.approx(0.02)
    assert cash["etf_fallback_cash"] == pytest.approx(0.09)
    assert cash["unassigned_portfolio_cash"] == pytest.approx(0.35)
    assert (
        cash["stock_unallocated_cash"] + cash["etf_reserve_cash"] + cash["unassigned_portfolio_cash"]
        == pytest.approx(summary["total_cash"])
    )

    # Overspending stock budget must fail closed
    with pytest.raises(ValueError, match="exceeds stock_budget"):
        combine_stock_and_etf_portfolio_summary(
            stock_targets,
            feas,
            stock_budget=0.30,
            etf_budget=0.20,
        )

    # Budget sum > 1.0 must fail closed
    with pytest.raises(ValueError, match="exceeds 1.0"):
        combine_stock_and_etf_portfolio_summary(
            stock_targets,
            feas,
            stock_budget=0.85,
            etf_budget=0.20,
        )
