import pandas as pd
import pytest

from short_alpha_admission.execution.accounting import daily_pnl


def test_daily_pnl_keeps_scenario_capital_budgets_independent():
    executions = pd.DataFrame(
        [
            {
                "strategy_id": "s",
                "strategy_version": "v1",
                "scenario_id": scenario,
                "stock_code": "000001.SZ",
                "signal_date": pd.Timestamp("2024-01-02"),
                "entry_date": pd.Timestamp("2024-01-02"),
                "hold_days": 2,
                "can_enter": True,
                "filled_weight": 0.6,
                "requested_notional": 0.6,
                "filled_notional": 0.6,
                "entry_price": 10.0,
                "entry_cost": 0.0,
                "stop_loss_pct": 0.0,
                "trailing_stop_pct": 0.0,
            }
            for scenario in ("research", "validation")
        ]
        + [
            {
                "strategy_id": "s",
                "strategy_version": "v1",
                "scenario_id": "research",
                "stock_code": "000002.SZ",
                "signal_date": pd.Timestamp("2024-01-02"),
                "entry_date": pd.Timestamp("2024-01-02"),
                "hold_days": 2,
                "can_enter": True,
                "filled_weight": 0.6,
                "requested_notional": 0.6,
                "filled_notional": 0.6,
                "entry_price": 10.0,
                "entry_cost": 0.0,
                "stop_loss_pct": 0.0,
                "trailing_stop_pct": 0.0,
            }
        ]
    )
    prices = pd.DataFrame(
        {
            "stock_code": ["000001.SZ"] * 2 + ["000002.SZ"] * 2,
            "trade_date": pd.to_datetime(["2024-01-02", "2024-01-03"] * 2),
            "close": [10.0, 10.1, 10.0, 10.1],
            "volume": [100000] * 4,
            "down_limit": [0.0] * 4,
        }
    )

    daily, _ = daily_pnl(executions, prices)

    assert set(daily["scenario_id"]) == {"research", "validation"}
    assert daily.groupby("scenario_id")["capital_usage"].max().max() <= 1.0


def test_daily_pnl_preserves_asymmetric_entry_and_exit_costs():
    executions = pd.DataFrame([{
        "strategy_id": "s", "strategy_version": "v1", "scenario_id": "taxed",
        "stock_code": "000001.SZ", "signal_date": pd.Timestamp("2024-01-02"),
        "entry_date": pd.Timestamp("2024-01-02"), "hold_days": 2, "can_enter": True,
        "filled_weight": 0.5, "requested_notional": 0.5, "filled_notional": 0.5,
        "entry_price": 10.0, "entry_cost": 0.0005, "exit_cost": 0.0015,
        "stop_loss_pct": 0.0, "trailing_stop_pct": 0.0,
    }])
    prices = pd.DataFrame({
        "stock_code": ["000001.SZ", "000001.SZ"],
        "trade_date": pd.to_datetime(["2024-01-02", "2024-01-03"]),
        "close": [10.0, 10.0], "volume": [100000, 100000], "down_limit": [9.0, 9.0],
    })

    daily, ledger = daily_pnl(executions, prices)

    assert ledger["entry_cost"].sum() == 0.0005
    assert ledger["exit_cost"].sum() == 0.0015
    assert daily["net_return"].sum() == -0.002


def test_open_tranche_keeps_cash_occupied_for_later_entries():
    executions = pd.DataFrame([
        {
            "strategy_id": "s", "strategy_version": "v1", "scenario_id": "base",
            "stock_code": stock_code, "signal_date": entry_date,
            "entry_date": entry_date, "hold_days": 10, "can_enter": True,
            "filled_weight": 1.0, "requested_notional": 1.0,
            "filled_notional": 1.0, "entry_price": 10.0,
            "entry_cost": 0.0, "exit_cost": 0.0,
            "stop_loss_pct": 0.0, "trailing_stop_pct": 0.0,
        }
        for stock_code, entry_date in [
            ("000001.SZ", pd.Timestamp("2024-01-02")),
            ("000002.SZ", pd.Timestamp("2024-01-03")),
        ]
    ])
    prices = pd.DataFrame([
        {
            "stock_code": stock_code, "trade_date": date, "close": 10.0,
            "volume": 100_000, "down_limit": 9.0,
        }
        for stock_code in ("000001.SZ", "000002.SZ")
        for date in pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04"])
    ])

    daily, ledger = daily_pnl(executions, prices)

    assert daily["capital_usage"].tolist() == [1.0, 1.0, 1.0]
    assert ledger.loc[ledger["stock_code"].eq("000002.SZ"), "weight"].eq(0.0).all()
    assert ledger.loc[ledger["stock_code"].eq("000001.SZ"), "exit_date"].isna().all()


def test_daily_nav_is_compounded_independently_by_scenario():
    executions = pd.DataFrame([
        {
            "strategy_id": "s", "strategy_version": "v1", "scenario_id": scenario,
            "stock_code": stock_code, "signal_date": pd.Timestamp("2024-01-02"),
            "entry_date": pd.Timestamp("2024-01-02"), "hold_days": 2,
            "can_enter": True, "filled_weight": 1.0,
            "requested_notional": 1.0, "filled_notional": 1.0,
            "entry_price": 10.0, "entry_cost": 0.0, "exit_cost": 0.0,
            "stop_loss_pct": 0.0, "trailing_stop_pct": 0.0,
        }
        for scenario, stock_code in [
            ("up", "000001.SZ"),
            ("down", "000002.SZ"),
        ]
    ])
    prices = pd.DataFrame({
        "stock_code": ["000001.SZ"] * 2 + ["000002.SZ"] * 2,
        "trade_date": pd.to_datetime(["2024-01-02", "2024-01-03"] * 2),
        "close": [10.0, 11.0, 10.0, 9.0],
        "volume": [100_000] * 4,
        "down_limit": [8.0] * 4,
    })

    daily, _ = daily_pnl(executions, prices)
    final_nav = daily.groupby("scenario_id")["nav"].last().to_dict()

    assert final_nav == pytest.approx({"up": 1.1, "down": 0.9})


def test_stop_loss_does_not_override_the_scheduled_exit_bar():
    executions = pd.DataFrame([{
        "strategy_id": "s", "strategy_version": "v1", "scenario_id": "stop",
        "stock_code": "000001.SZ", "signal_date": pd.Timestamp("2024-01-01"),
        "entry_date": pd.Timestamp("2024-01-02"), "hold_days": 2, "can_enter": True,
        "filled_weight": 1.0, "requested_notional": 1.0, "filled_notional": 1.0,
        "entry_price": 10.0, "entry_cost": 0.0, "exit_cost": 0.0,
        "stop_loss_pct": 0.05, "trailing_stop_pct": 0.0,
    }])
    prices = pd.DataFrame({
        "stock_code": ["000001.SZ"] * 3,
        "trade_date": pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04"]),
        "close": [10.0, 9.4, 8.0], "volume": [100000] * 3,
        "down_limit": [9.0, 9.0, 7.0],
    })

    daily, ledger = daily_pnl(executions, prices)

    assert ledger["trade_date"].max() == pd.Timestamp("2024-01-03")
    assert ledger["exit_status"].unique().tolist() == ["scheduled"]
    assert ledger["exit_date"].unique().tolist() == [pd.Timestamp("2024-01-03")]
    assert daily["net_return"].sum() == pytest.approx(-0.06)


def test_stop_loss_metadata_is_consistent_across_the_tranche():
    executions = pd.DataFrame([{
        "strategy_id": "s", "strategy_version": "v1", "scenario_id": "stop",
        "stock_code": "000001.SZ", "signal_date": pd.Timestamp("2024-01-01"),
        "entry_date": pd.Timestamp("2024-01-02"), "hold_days": 3, "can_enter": True,
        "filled_weight": 1.0, "requested_notional": 1.0, "filled_notional": 1.0,
        "entry_price": 10.0, "entry_cost": 0.0, "exit_cost": 0.0,
        "stop_loss_pct": 0.05, "trailing_stop_pct": 0.0,
    }])
    prices = pd.DataFrame({
        "stock_code": ["000001.SZ"] * 3,
        "trade_date": pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04"]),
        "close": [10.0, 9.4, 9.0], "volume": [100000] * 3,
        "down_limit": [9.0, 9.0, 8.0],
    })

    _, ledger = daily_pnl(executions, prices)

    assert ledger["exit_status"].unique().tolist() == ["stop_loss"]
    assert ledger["exit_date"].unique().tolist() == [pd.Timestamp("2024-01-04")]
