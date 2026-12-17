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


def test_daily_pnl_ex_rights_adj_factor_and_no_false_stop_loss():
    """A 10-for-5 split (raw price -33.3%) must neither book a loss nor trigger stop-loss."""
    executions = pd.DataFrame([{
        "strategy_id": "s", "strategy_version": "v1", "scenario_id": "adj",
        "stock_code": "000001.SZ", "signal_date": pd.Timestamp("2024-01-01"),
        "entry_date": pd.Timestamp("2024-01-02"), "hold_days": 3, "can_enter": True,
        "filled_weight": 1.0, "requested_notional": 1.0, "filled_notional": 1.0,
        "entry_price": 15.0, "entry_cost": 0.0, "exit_cost": 0.0,
        "stop_loss_pct": 0.12, "trailing_stop_pct": 0.15,
    }])
    prices = pd.DataFrame({
        "stock_code": ["000001.SZ"] * 3,
        "trade_date": pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04"]),
        "close": [15.0, 10.2, 10.5],  # ex-rights 1.5x split on Jan 3 (+2% real gain)
        "adj_factor": [1.0, 1.5, 1.5],
        "volume": [100000] * 3,
        "down_limit": [13.5, 9.0, 9.0],
    })

    daily, ledger = daily_pnl(executions, prices)

    assert ledger["exit_status"].unique().tolist() == ["scheduled"]
    assert daily["net_return"].tolist() == pytest.approx([0.0, 0.02, 10.5 / 10.2 - 1.0], rel=1e-6)


def test_daily_pnl_ex_rights_pct_change_fallback():
    """Without adj_factor, exchange pct_change preserves ex-dividend return and prevents false stops."""
    executions = pd.DataFrame([{
        "strategy_id": "s", "strategy_version": "v1", "scenario_id": "pct",
        "stock_code": "000001.SZ", "signal_date": pd.Timestamp("2024-01-01"),
        "entry_date": pd.Timestamp("2024-01-02"), "hold_days": 3, "can_enter": True,
        "filled_weight": 1.0, "requested_notional": 1.0, "filled_notional": 1.0,
        "entry_price": 10.0, "entry_cost": 0.0, "exit_cost": 0.0,
        "stop_loss_pct": 0.10, "trailing_stop_pct": 0.0,
    }])
    prices = pd.DataFrame({
        "stock_code": ["000001.SZ"] * 3,
        "trade_date": pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04"]),
        "close": [10.0, 8.5, 8.67],  # 15% cash div on Jan 3; true return 0% then +2%
        "pct_change": [0.0, 0.0, 2.0],
        "volume": [100000] * 3,
        "down_limit": [9.0, 7.65, 7.65],
    })

    daily, ledger = daily_pnl(executions, prices)

    assert ledger["exit_status"].unique().tolist() == ["scheduled"]
    assert daily["net_return"].tolist() == pytest.approx([0.0, 0.0, 0.02], rel=1e-6)


def test_apply_execution_tranche_divisor_avoids_lot_too_small():
    """Cyclical signals with tranche_divisor=1 must not be divided by hold_days into sub-lot orders."""
    from short_alpha_admission.execution.simulator import ExecutionConfig, apply_execution

    signals = pd.DataFrame([{
        "strategy_id": "cyc", "strategy_version": "v1", "stock_code": "sh.600519",
        "signal_date": pd.Timestamp("2024-01-02"), "target_weight": 0.01,
        "hold_days": 20, "tranche_divisor": 1, "side": "long",
    }])
    prices = pd.DataFrame([
        {
            "stock_code": "sh.600519", "trade_date": pd.Timestamp("2024-01-02"),
            "open": 80.0, "vwap": 80.0, "close": 80.0, "volume": 1_000_000,
            "amount_cny": 80_000_000.0, "up_limit": 88.0, "down_limit": 72.0, "is_st_static": False,
        },
        {
            "stock_code": "sh.600519", "trade_date": pd.Timestamp("2024-01-03"),
            "open": 80.0, "vwap": 80.0, "close": 80.0, "volume": 1_000_000,
            "amount_cny": 80_000_000.0, "up_limit": 88.0, "down_limit": 72.0, "is_st_static": False,
        },
    ])
    cfg = ExecutionConfig(capital_base_cny=10_000_000.0, min_amount_cny=10_000_000.0)
    # Without tranche_divisor: 10M * 0.01 / 20 = 5,000 CNY < 100 * 80 = 8,000 CNY -> LOT_TOO_SMALL
    ex_default = apply_execution(signals.drop(columns=["tranche_divisor"]), prices, cfg)
    assert ex_default.loc[0, "reject_reason"] == "LOT_TOO_SMALL"
    # With tranche_divisor=1: 10M * 0.01 / 1 = 100,000 CNY -> 1,200 shares filled
    ex_cyclical = apply_execution(signals, prices, cfg)
    assert bool(ex_cyclical.loc[0, "can_enter"]) is True
    assert ex_cyclical.loc[0, "filled_shares"] == 1200.0


@pytest.mark.parametrize("missing", [float("nan"), pd.NA, None])
def test_legacy_fills_keep_close_exit_without_new_ma_stop(missing):
    """38 appends new fills to immutable rows written before MA stops and exit models."""
    dates = pd.bdate_range("2026-12-14", periods=4)
    base = {
        "strategy_id": "s", "strategy_version": "v1", "scenario_id": "paper",
        "stock_code": "sh.600000", "signal_date": dates[0] - pd.Timedelta(days=3),
        "entry_date": dates[0], "hold_days": 4, "can_enter": True,
        "filled_weight": 0.1, "requested_notional": 1000.0, "filled_notional": 1000.0,
        "entry_price": 10.0, "entry_cost": 0.0, "exit_cost": 0.0,
    }
    prices = pd.DataFrame({
        "stock_code": base["stock_code"], "trade_date": dates,
        "open": [10.0, 10.0, 9.5, 10.5], "close": [10.0, 9.0, 9.0, 11.0], "volume": 100000,
    })
    old = dict(base, tranche_id="old", ma_stop_window=missing, exit_model=missing)
    new = dict(base, tranche_id="new", ma_stop_window=2, exit_model="next_open")
    mixed = pd.DataFrame([old, new])
    expected = pd.DataFrame([dict(old, ma_stop_window=0, exit_model="close"), new])
    daily, positions = daily_pnl(mixed, prices)
    expected_daily, expected_positions = daily_pnl(expected, prices)
    pd.testing.assert_frame_equal(daily, expected_daily)
    pd.testing.assert_frame_equal(positions, expected_positions)
    assert positions.groupby("tranche_id").exit_status.first().to_dict() == {"old": "scheduled", "new": "ma2_stop"}
    assert pd.isna(mixed.loc[0, "ma_stop_window"])
