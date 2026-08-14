from __future__ import annotations

import pandas as pd

from short_alpha_admission.execution.accounting import daily_pnl
from short_alpha_admission.execution import ExecutionConfig, _next_bar, apply_execution
from short_alpha_admission.review.combination import combination_board


def _prices() -> pd.DataFrame:
    rows = []
    for code, amount in [("000001.SZ", 1_000_000_000), ("000002.SZ", 500_000_000)]:
        for date in pd.date_range("2026-01-01", periods=30, freq="D"):
            rows.append({"stock_code": code, "trade_date": date, "open": 10.0, "vwap": 10.0,
                         "close": 10.0, "amount_cny": amount, "volume": 1_000_000,
                         "up_limit": 11.0, "down_limit": 9.0, "is_st_static": False})
    return pd.DataFrame(rows)


def _signals() -> pd.DataFrame:
    return pd.DataFrame({"stock_code": ["000001.SZ", "000002.SZ"],
                         "signal_date": [pd.Timestamp("2026-01-25")] * 2,
                         "target_weight": [2.0, 2.0], "hold_days": [3, 3],
                         "strategy_id": ["candidate"] * 2, "strategy_version": ["v1"] * 2,
                         "side": ["long"] * 2})


def test_adv_percentile_is_prefix_stable():
    prices = _prices()
    first = _next_bar(prices[prices["trade_date"].lt(pd.Timestamp("2026-01-22"))], ExecutionConfig())
    second = _next_bar(prices, ExecutionConfig())
    first = first[["stock_code", "trade_date", "adv_percentile"]].dropna()
    second = second[["stock_code", "trade_date", "adv_percentile"]]
    merged = first.merge(second, on=["stock_code", "trade_date"], suffixes=("_before", "_after"))
    assert (merged["adv_percentile_before"] == merged["adv_percentile_after"]).all()


def test_capital_is_clipped_at_entry_without_global_history_rescale():
    prices = _prices()
    executions = apply_execution(_signals(), prices, ExecutionConfig(min_amount_cny=1, slippage_mode="none"))
    daily, ledger = daily_pnl(executions, prices)
    assert daily["capital_usage"].max() <= 1.0 + 1e-9
    assert ledger["capital_scale_factor"].min() < 1.0
    assert set(ledger.loc[ledger["capital_scale_factor"].lt(1), "capital_limit_reason"]) == {"ENTRY_CASH_CLIPPED"}


def test_add_one_uses_predeclared_nonzero_weight_and_retains_cash():
    dates = pd.date_range("2026-01-01", periods=4)
    daily = pd.DataFrame({
        "trade_date": list(dates) * 2, "strategy_id": ["base"] * 4 + ["candidate"] * 4,
        "net_return": [0.0] * 4 + [0.01] * 4, "capital_usage": [1.0] * 8,
    })
    board = combination_board(daily, {"base": 0.25}, {"candidate": [0.10]})
    row = board[board["comparison"].eq("add_one")].iloc[0]
    assert row["candidate_weight"] == 0.10
    assert row["cash_weight"] == 0.65
    assert row["delta_total_return_vs_base"] > 0
