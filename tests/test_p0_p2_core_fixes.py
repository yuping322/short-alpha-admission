"""Focused regression tests for P0-P2 SAA core bugfixes and speedups."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.execution.accounting import compute_netted_turnover, daily_pnl
from short_alpha_admission.execution.risk import attach_pit_industry
from short_alpha_admission.execution.simulator import ExecutionConfig, apply_execution
from short_alpha_admission.paper.main import _apply_paper_fill_price
from short_alpha_admission.paper.rebalance import (
    DEFAULT_SPARSE_SINGLE_STOCK_CAP,
    cap_sparse_sleeve_weights,
    plan_netted_delta_orders,
    settle_netted_delta_orders,
)
from short_alpha_admission_extensions.strategies.factor_utils import attach_complete_industry
from short_alpha_admission_extensions.strategies.industry_composite_rotation import (
    build_industry_composite_rotation,
)
from short_alpha_admission_extensions.strategies.industry_reversal import (
    build_industry_reversal,
)
from tests._batch3_fixtures import Batch3Provider


# ── P0 #1: Sparse-sleeve single-stock concentration cap ──────────────────


def test_sparse_sleeve_n1_does_not_concentrate_5pct_into_one_stock() -> None:
    """When panic_rebound_v1 (5% sleeve, top_n=5) fires n=1 stock with target_weight=1.0,
    cap_sparse_sleeve_weights must cap it at 1.0% portfolio weight (0.20 sleeve weight)
    leaving 80% of the sleeve as CASH rather than dumping 5.0% into 1 stock."""
    signals = pd.DataFrame([{
        "strategy_id": "panic_rebound_v1",
        "signal_date": pd.Timestamp("2026-12-04"),
        "stock_code": "sz.002651",
        "target_weight": 1.0,
    }])
    capped = cap_sparse_sleeve_weights(signals, sleeve_allocation=0.05, top_n=5)
    sleeve_w = float(capped["target_weight"].iloc[0])
    portfolio_w = sleeve_w * 0.05
    assert sleeve_w == pytest.approx(0.20)
    assert portfolio_w == pytest.approx(0.01)
    assert portfolio_w <= DEFAULT_SPARSE_SINGLE_STOCK_CAP


def test_sparse_sleeve_respects_default_1_5pct_cap_when_implied_slot_exceeds_cap() -> None:
    """For a 10% sleeve with top_n=5 (implied 2.0%/stock) firing n=1 stock,
    default 1.5% cap overrides 2.0% so single-stock portfolio weight <= 1.5%."""
    signals = pd.DataFrame([{
        "strategy_id": "sparse_sleeve",
        "signal_date": pd.Timestamp("2026-12-04"),
        "stock_code": "sh.600001",
        "target_weight": 1.0,
    }])
    capped = cap_sparse_sleeve_weights(signals, sleeve_allocation=0.10, top_n=5)
    portfolio_w = float(capped["target_weight"].iloc[0]) * 0.10
    assert portfolio_w == pytest.approx(0.015)


def test_sparse_sleeve_full_basket_unchanged() -> None:
    """When all top_n=5 stocks fire equal-weight, weights remain untouched."""
    signals = pd.DataFrame([
        {
            "strategy_id": "pead_profit_gap_v1",
            "signal_date": pd.Timestamp("2026-12-04"),
            "stock_code": f"sz.00000{i}",
            "target_weight": 0.20,
        }
        for i in range(1, 6)
    ])
    capped = cap_sparse_sleeve_weights(signals, sleeve_allocation=0.06, top_n=5)
    assert np.allclose(capped["target_weight"], 0.20)
    assert (capped["target_weight"] * 0.06).sum() == pytest.approx(0.06)


# ── P0 #2: Netted delta rebalancing & accounting ─────────────────────────


def test_netted_delta_planning_reduces_lot_too_small_and_eliminates_wash_trades() -> None:
    """Overlapping sleeves aggregate BEFORE 100-share rounding, and held positions
    net against targets so each stock has at most one net action (zero wash trades)."""
    # Stock A: wanted by 2 sleeves (0.00018 + 0.00018 = 0.00036 -> ¥3,600 on ¥10M).
    # Individually ¥1,800 < 1 lot at ¥30 (¥3,000) -> BOTH would fail LOT_TOO_SMALL.
    # Aggregated ¥3,600 -> BUY 100 shares!
    # Stock B: currently held at 0.010 (¥100,000 = 10,000 shares @ ¥10), target 0.010 -> HOLD (no wash trade!).
    # Stock C: currently held at 0.010 (¥100,000), target 0.004 (¥40,000) -> NET SELL 6,000 shares (never buy+sell).
    # Stock D: currently held at 0.005 (¥50,000), target 0.0 -> FULL SELL.
    targets = pd.DataFrame([
        {"signal_date": "2026-12-04", "stock_code": "sh.600001", "strategy_id": "s1", "feasible_weight": 0.00018},
        {"signal_date": "2026-12-04", "stock_code": "sh.600001", "strategy_id": "s2", "feasible_weight": 0.00018},
        {"signal_date": "2026-12-04", "stock_code": "sh.600002", "strategy_id": "s1", "feasible_weight": 0.010},
        {"signal_date": "2026-12-04", "stock_code": "sh.600003", "strategy_id": "s1", "feasible_weight": 0.004},
    ])
    holdings = pd.DataFrame([
        {"stock_code": "sh.600002", "portfolio_weight": 0.010},
        {"stock_code": "sh.600003", "portfolio_weight": 0.010},
        {"stock_code": "sh.600004", "portfolio_weight": 0.005},
    ])
    ref_prices = {
        "sh.600001": 30.0,
        "sh.600002": 10.0,
        "sh.600003": 10.0,
        "sh.600004": 10.0,
    }
    plan = plan_netted_delta_orders(
        targets, holdings, capital_base_cny=10_000_000.0, reference_prices=ref_prices, lot_size=100,
    )
    # Zero duplicate stock rows -> wash trades are impossible
    assert plan["stock_code"].is_unique
    by_code = plan.set_index("stock_code")

    assert by_code.loc["sh.600001", "action"] == "BUY"
    assert by_code.loc["sh.600001", "order_shares"] == pytest.approx(100.0)
    assert by_code.loc["sh.600002", "action"] == "HOLD"
    assert by_code.loc["sh.600002", "order_shares"] == pytest.approx(0.0)
    assert by_code.loc["sh.600003", "action"] == "SELL"
    assert by_code.loc["sh.600003", "order_shares"] == pytest.approx(6000.0)
    assert by_code.loc["sh.600004", "action"] == "SELL"
    assert by_code.loc["sh.600004", "order_shares"] == pytest.approx(5000.0)


def test_settle_netted_delta_orders_eliminates_per_tranche_lot_too_small() -> None:
    """Under naive per-sleeve/per-tranche settlement, two sleeves wanting ¥1,800 each
    (or a hold_days=20 sleeve sliced by 1/20) fail LOT_TOO_SMALL; unified netted
    delta settlement aggregates across sleeves and sizes the full net delta once."""
    dates = pd.to_datetime(["2026-12-03", "2026-12-04"])
    prices = pd.DataFrame([
        {
            "stock_code": "sh.600323", "trade_date": d,
            "open": 30.0, "high": 31.0, "low": 29.0, "close": 30.0, "vwap": 30.0,
            "volume": 5_000_000.0, "amount_cny": 150_000_000.0,
            "up_limit": 33.0, "down_limit": 27.0, "is_st_static": False,
        }
        for d in dates
    ])
    calendar = pd.DataFrame({"trade_date": dates, "is_open": [1, 1]})
    # Two sleeves each requesting 0.00018 portfolio weight (¥1,800 on ¥10M, hold_days=20)
    pending = pd.DataFrame([
        {
            "strategy_id": "s1", "strategy_version": "v1",
            "signal_date": pd.Timestamp("2026-12-03"), "stock_code": "sh.600323",
            "target_weight": 0.0036, "portfolio_weight": 0.05,
            "feasible_portfolio_weight": 0.00018, "hold_days": 20,
            "side": "long", "entry_model": "next_vwap", "tranche_id": "s1:v1:20261203:sh.600323:close",
        },
        {
            "strategy_id": "s2", "strategy_version": "v1",
            "signal_date": pd.Timestamp("2026-12-03"), "stock_code": "sh.600323",
            "target_weight": 0.0036, "portfolio_weight": 0.05,
            "feasible_portfolio_weight": 0.00018, "hold_days": 20,
            "side": "long", "entry_model": "next_vwap", "tranche_id": "s2:v1:20261203:sh.600323:close",
        },
    ])
    # Baseline naive per-sleeve execution fails LOT_TOO_SMALL on BOTH rows
    naive_cfg = ExecutionConfig(
        one_way_cost=0.0015, capital_base_cny=500_000.0, entry_model="next_vwap",
        slippage_mode="fixed", fixed_slippage_bps=5.0,
    )
    naive_s1 = apply_execution(pending.iloc[[0]], prices, naive_cfg, calendar=calendar)
    assert naive_s1["reject_reason"].iloc[0] == "LOT_TOO_SMALL"

    # Unified netted delta settlement combines both sleeves (¥3,600 -> 100 shares @ ¥30)
    acct_cfg = ExecutionConfig(
        one_way_cost=0.0015, capital_base_cny=10_000_000.0, entry_model="next_vwap",
        slippage_mode="fixed", fixed_slippage_bps=5.0,
    )
    settled = settle_netted_delta_orders(
        pending, prices, calendar, acct_cfg,
        sleeve_weights={"s1": 0.05, "s2": 0.05},
        states={"s1": "ACTIVE", "s2": "ACTIVE"},
        prior_open_holdings=None,
        total_capital_base_cny=10_000_000.0,
        paper_slippage_bps=5.0,
        settle_date="2026-12-04",
        apply_paper_fill_price_fn=_apply_paper_fill_price,
    )
    assert len(settled) == 2
    assert settled["can_enter"].all()
    assert (settled["reject_reason"] == "").all()
    assert (settled["account_netted_shares"] == 100.0).all()
    assert settled["filled_shares"].sum() == pytest.approx(100.0)
    assert np.allclose(settled["capital_base_cny"], 500_000.0)

    # If the account ALREADY holds 0.00040 (> 0.00036 target), netted settlement holds with 0 buys
    already_held = pd.DataFrame([{"stock_code": "sh.600323", "portfolio_weight": 0.00040}])
    settled_hold = settle_netted_delta_orders(
        pending, prices, calendar, acct_cfg,
        sleeve_weights={"s1": 0.05, "s2": 0.05},
        states={"s1": "ACTIVE", "s2": "ACTIVE"},
        prior_open_holdings=already_held,
        total_capital_base_cny=10_000_000.0,
        paper_slippage_bps=5.0,
        settle_date="2026-12-04",
        apply_paper_fill_price_fn=_apply_paper_fill_price,
    )
    assert (settled_hold["paper_status"] == "NETTED_HOLD").all()
    assert settled_hold["filled_shares"].sum() == 0.0


def test_accounting_opt_in_netted_rebalance_eliminates_wash_trade_turnover() -> None:
    """In accounting.daily_pnl, netted_rebalance=True nets same-day entry+exit on
    the same stock, reducing turnover & costs while leaving default False unchanged."""
    dates = pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04"])
    prices = pd.DataFrame([
        {"stock_code": "000001.SZ", "trade_date": d, "close": 10.0, "volume": 100_000, "down_limit": 9.0}
        for d in dates
    ])
    # Tranche 1 enters Jan 2 (w=0.5, hold_days=2 -> exits Jan 3 close).
    # Tranche 2 enters Jan 3 (w=0.5, hold_days=2 -> exits Jan 4 close).
    # On Jan 3, Tranche 1 exits 0.5 AND Tranche 2 enters 0.5 on the exact same stock -> 100% wash trade!
    executions = pd.DataFrame([
        {
            "strategy_id": "s", "strategy_version": "v1", "scenario_id": "base",
            "stock_code": "000001.SZ", "signal_date": pd.Timestamp("2024-01-02"),
            "entry_date": pd.Timestamp("2024-01-02"), "hold_days": 2, "can_enter": True,
            "filled_weight": 0.5, "requested_notional": 500_000.0, "filled_notional": 500_000.0,
            "capital_base_cny": 1_000_000.0, "entry_price": 10.0,
            "entry_cost": 0.001, "exit_cost": 0.001,
            "stop_loss_pct": 0.0, "trailing_stop_pct": 0.0,
        },
        {
            "strategy_id": "s", "strategy_version": "v1", "scenario_id": "base",
            "stock_code": "000001.SZ", "signal_date": pd.Timestamp("2024-01-03"),
            "entry_date": pd.Timestamp("2024-01-03"), "hold_days": 2, "can_enter": True,
            "filled_weight": 0.5, "requested_notional": 500_000.0, "filled_notional": 500_000.0,
            "capital_base_cny": 1_000_000.0, "entry_price": 10.0,
            "entry_cost": 0.001, "exit_cost": 0.001,
            "stop_loss_pct": 0.0, "trailing_stop_pct": 0.0,
        },
    ])
    strict_daily, ledger = daily_pnl(executions, prices, netted_rebalance=False)
    netted_daily, _ = daily_pnl(executions, prices, netted_rebalance=True)

    # On Jan 3 (row index 1): strict pays full entry+exit turnover (0.5 one-way) & cost (0.002).
    assert strict_daily.loc[1, "one_way_turnover"] == pytest.approx(0.5)
    assert strict_daily.loc[1, "entry_cost_return"] + strict_daily.loc[1, "exit_cost_return"] == pytest.approx(0.002)

    # Under netted_rebalance=True: Jan 3 wash trade (0.5) is netted to 0 turnover and 0 cost!
    assert netted_daily.loc[1, "one_way_turnover"] == pytest.approx(0.0)
    assert netted_daily.loc[1, "entry_cost_return"] == pytest.approx(0.0)
    assert netted_daily.loc[1, "exit_cost_return"] == pytest.approx(0.0)
    assert netted_daily.loc[1, "wash_trade_eliminated_weight"] == pytest.approx(0.5)
    assert netted_daily["nav"].iloc[-1] > strict_daily["nav"].iloc[-1]

    # Helper matches directly
    net_summary = compute_netted_turnover(ledger)
    jan3 = net_summary[net_summary["trade_date"].eq(pd.Timestamp("2024-01-03"))].iloc[0]
    assert jan3["wash_overlap_weight"] == pytest.approx(0.5)
    assert jan3["net_entry_notional"] == pytest.approx(0.0)
    assert jan3["net_exit_notional"] == pytest.approx(0.0)


# ── P1 #4: Unified sw2021_membership_daily.parquet reader (daily + compact) ─


def test_attach_complete_industry_and_strategies_support_compact_change_event_table(tmp_path: Path) -> None:
    """Both compact change-event industry tables (with l2_name/industry columns and
    sparse effective dates) and daily-expanded tables must produce identical signals
    for industry_composite_rotation_v1, industry_reversal_v1, and risk.attach_pit_industry."""
    daily_provider = Batch3Provider()

    class CompactIndustryProvider(Batch3Provider):
        def read(self, dataset_id, request):
            df = super().read(dataset_id, request)
            if dataset_id == "industry_pit" and not df.empty:
                # Collapse daily rows into a compact 1-row-per-stock change-event table
                # using sw2021_membership_daily.parquet column names (l2_name + industry)
                # and microsecond timestamps to also test datetime64[us] vs [ns] alignment.
                compact = (
                    df.sort_values(["stock_code", "trade_date"])
                    .groupby("stock_code", as_index=False)
                    .first()
                    .rename(columns={"industry_l2": "l2_name"})
                )
                compact["trade_date"] = compact["trade_date"].astype("datetime64[us]")
                compact["industry"] = compact["l2_name"]
                return compact[["trade_date", "stock_code", "industry", "l2_name"]]
            return df

    compact_provider = CompactIndustryProvider()

    # 1. Direct attach_complete_industry parity
    req_start, req_end = "2024-01-01", "2024-06-30"
    sig_comp_daily, _ = build_industry_composite_rotation(
        tmp_path, req_start, req_end, data_provider=daily_provider,
    )
    sig_comp_compact, _ = build_industry_composite_rotation(
        tmp_path, req_start, req_end, data_provider=compact_provider,
    )
    assert not sig_comp_daily.empty
    pd.testing.assert_frame_equal(
        sig_comp_daily[["signal_date", "stock_code", "score", "target_weight"]].reset_index(drop=True),
        sig_comp_compact[["signal_date", "stock_code", "score", "target_weight"]].reset_index(drop=True),
    )

    sig_rev_daily, _ = build_industry_reversal(
        tmp_path, req_start, req_end, data_provider=daily_provider,
    )
    sig_rev_compact, _ = build_industry_reversal(
        tmp_path, req_start, req_end, data_provider=compact_provider,
    )
    assert not sig_rev_daily.empty
    pd.testing.assert_frame_equal(
        sig_rev_daily[["signal_date", "stock_code", "score", "target_weight"]].reset_index(drop=True),
        sig_rev_compact[["signal_date", "stock_code", "score", "target_weight"]].reset_index(drop=True),
    )

    # 2. risk.attach_pit_industry with compact table
    sample_holdings = sig_rev_compact[["signal_date", "stock_code"]].head(10).rename(
        columns={"signal_date": "trade_date"}
    )
    attached = attach_pit_industry(sample_holdings, compact_provider)
    assert attached["industry"].notna().all()
    assert (attached["industry_data_issue"] == "").all()

    # 3. Direct attach_complete_industry with mid-period reclassification (no lookahead!)
    panel = pd.DataFrame({
        "stock_code": ["sh.600001"] * 3,
        "trade_date": pd.to_datetime(["2024-01-02", "2024-01-05", "2024-01-10"]),
        "close": [10.0, 11.0, 12.0],
    })
    compact_events = pd.DataFrame({
        "stock_code": ["sh.600001", "sh.600001"],
        "trade_date": pd.to_datetime(["2024-01-02", "2024-01-08"]),
        "l2_name": ["银行", "证券"],
    })
    merged = attach_complete_industry(panel, compact_events)
    assert merged["industry_l2"].tolist() == ["银行", "银行", "证券"]
