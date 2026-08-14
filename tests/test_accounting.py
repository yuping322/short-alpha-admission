import pandas as pd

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
