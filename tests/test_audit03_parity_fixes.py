"""Adversarial regression tests for Audit 03 (Backtest-Live-Shadow Parity) P0/P1 bugs A03-01..A03-09."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.etf.book_comparison import replay_dynamic_cash_sweep
from short_alpha_admission.etf.defense import Market
from short_alpha_admission.etf.execution import (
    plan_etf_netted_delta_orders,
    project_etf_feasibility,
)
from short_alpha_admission.execution.accounting import daily_pnl
from short_alpha_admission.execution.simulator import ExecutionConfig, apply_execution
from short_alpha_admission.paper.account import settle_account
from short_alpha_admission.paper.main import _prior_open_holdings, enhance_daily_pnl
from short_alpha_admission.paper.rebalance import (
    plan_netted_delta_orders,
    settle_netted_delta_orders,
)
from short_alpha_admission.paper.reconcile import paper_deviation_attribution


# ---------------------------------------------------------------------------
# A03-01 (P0): FORWARD books must support opt-in account_execution=True
# ---------------------------------------------------------------------------
def test_a03_01_forward_book_supports_account_execution(tmp_path: Path, monkeypatch) -> None:
    from short_alpha_admission.paper import main as paper_main
    from short_alpha_admission.workflows import paper as wf_paper

    captured: dict[str, object] = {}

    def _fake_run_paper_daily(**kwargs):
        captured.update(kwargs)
        return tmp_path / "session"

    monkeypatch.setattr(wf_paper, "run_paper_daily", _fake_run_paper_daily)
    monkeypatch.setattr(
        wf_paper,
        "execution_contract",
        lambda runtime, app: {
            "one_way_cost": 0.0015,
            "paper_slippage_bps": 5.0,
            "capital_base_cny": 500_000.0,
            "min_amount_cny": 10_000_000.0,
            "max_open_gap": 0.07,
            "participation_rate": 0.02,
        },
    )
    monkeypatch.setattr(wf_paper, "canonical_output_root", lambda root: tmp_path / "out")

    runtime = SimpleNamespace(
        start="2026-01-01",
        allocations=[SimpleNamespace(strategy_id="s1", enabled=True)],
    )
    wf_paper.run_due_session(
        project_root=tmp_path,
        app=SimpleNamespace(),
        runtime=runtime,
        profile_id="live_low_turnover_v1",
        book_id="main_book",
        trade_date="2026-06-02",
        activation_policy={},
        account_execution=True,
    )
    assert captured.get("book_kind") == "FORWARD"
    assert captured.get("account_execution") is True

    # Also verify run_paper_daily no longer rejects book_kind="FORWARD" when account_execution=True
    src = Path(paper_main.__file__).read_text(encoding="utf-8")
    assert 'book_kind.upper() not in {"REHEARSAL", "FORWARD"}' in src


# ---------------------------------------------------------------------------
# A03-02 (P0): execution/accounting.py MTM compounding & exit cost scaling
# ---------------------------------------------------------------------------
def test_a03_02_daily_pnl_mtm_compounding_no_phantom_profit() -> None:
    executions = pd.DataFrame([{
        "strategy_id": "s",
        "strategy_version": "v1",
        "scenario_id": "base",
        "stock_code": "sh.600001",
        "signal_date": pd.Timestamp("2026-06-01"),
        "entry_date": pd.Timestamp("2026-06-02"),
        "hold_days": 2,
        "can_enter": True,
        "filled_weight": 0.5,
        "requested_notional": 250_000.0,
        "filled_notional": 250_000.0,
        "entry_price": 10.0,
        "entry_cost": 0.0,
        "exit_cost": 0.001,
        "stop_loss_pct": 0.0,
        "trailing_stop_pct": 0.0,
    }])
    prices = pd.DataFrame({
        "stock_code": ["sh.600001", "sh.600001"],
        "trade_date": pd.to_datetime(["2026-06-02", "2026-06-03"]),
        "close": [9.0, 9.9],
        "volume": [1_000_000.0, 1_000_000.0],
        "down_limit": [8.0, 8.0],
    })
    daily, _ = daily_pnl(executions, prices)
    # True share-based NAV:
    # Start: 0.50 cash + 0.50 stock (@10.0)
    # Day0 close 9.0: stock = 0.45, total = 0.95
    # Day1 close 9.9: stock = 0.495, exit cost = 0.495 * 0.002 = 0.00099
    # Final NAV = 0.50 + 0.495 - 0.00099 = 0.99401
    expected_final_nav = 0.50 + 0.50 * (9.9 / 10.0) * (1.0 - 0.002)
    assert float(daily["nav"].iloc[-1]) == pytest.approx(expected_final_nav, abs=1e-6)


# ---------------------------------------------------------------------------
# A03-03 (P0): _prior_open_holdings excludes lots expiring on target date
# ---------------------------------------------------------------------------
def test_a03_03_prior_open_holdings_excludes_same_day_expiry(tmp_path: Path, monkeypatch) -> None:
    from short_alpha_admission.paper import main as paper_main
    session_dir = tmp_path / "sessions" / "trade_date=2026-06-03"
    session_dir.mkdir(parents=True)
    monkeypatch.setattr(paper_main, "_verified_committed_sessions", lambda book: [session_dir])
    pd.DataFrame([
        {
            "strategy_id": "s1",
            "stock_code": "sh.600001",
            "weight": 0.5,
            "capital_base_cny": 500_000.0,
            "exit_date": "2026-06-04",
            "run_state": "ACTIVE",
        },
        {
            "strategy_id": "s1",
            "stock_code": "sh.600002",
            "weight": 0.5,
            "capital_base_cny": 500_000.0,
            "exit_date": "2026-06-05",
            "run_state": "ACTIVE",
        },
    ]).to_parquet(session_dir / "holdings.parquet", index=False)

    survivors = _prior_open_holdings(
        tmp_path,
        date="2026-06-04",
        states={"s1": "ACTIVE"},
        capital_base_cny=500_000.0,
    )
    assert set(survivors["stock_code"]) == {"sh.600002"}


# ---------------------------------------------------------------------------
# A03-04 (P0): paper/account.py small dividend, 10-for-1 split, adj_factor fallback
# ---------------------------------------------------------------------------
def test_a03_04_small_cash_dividend_and_10_for_1_bonus_and_adj_factor_split() -> None:
    cfg = ExecutionConfig(
        one_way_cost=0.0015,
        capital_base_cny=500_000.0,
        min_amount_cny=0.0,
        slippage_mode="fixed",
        fixed_slippage_bps=5.0,
        min_commission_cny=5.0,
    )
    cal = pd.DataFrame({"trade_date": pd.to_datetime(["2026-06-02", "2026-06-03", "2026-06-04"]), "is_open": 1})

    # Case 1: Small cash dividend (0.194% < 0.3%) must be credited to cash
    holdings_div = pd.DataFrame([{
        "strategy_id": "s1", "strategy_version": "v1", "stock_code": "sh.600001",
        "entry_date": pd.Timestamp("2026-06-02"), "scheduled_exit_index": 5,
        "day_index": 1, "shares": 10_000, "entry_price": 10.0, "mark_price": 10.30,
        "peak_close": 10.30, "stop_loss_pct": 0.08, "trailing_stop_pct": 0.0,
        "capital_base_cny": 500_000.0, "exit_due": False, "exit_reason": "",
    }])
    prices_div = pd.DataFrame([{
        "stock_code": "sh.600001", "trade_date": pd.Timestamp("2026-06-03"),
        "open": 10.28, "high": 10.28, "low": 10.28, "close": 10.28,
        "volume": 1_000_000.0, "amount_cny": 50_000_000.0,
        "up_limit": 11.31, "down_limit": 9.25, "pct_change": 0.0,
    }])
    h_div, _, _, snap_div = settle_account(
        pd.DataFrame(), pd.DataFrame(), holdings_div, prices_div, cal, cfg,
        date="2026-06-03", cash=100_000.0,
    )
    assert snap_div["cash_cny"] == pytest.approx(100_200.0, abs=1e-2)
    assert float(h_div["entry_price"].iloc[0]) < 10.0

    # Case 2: 10-for-1 bonus share (ratio=1.10) must increase shares to 11,000
    holdings_10_1 = holdings_div.copy()
    holdings_10_1["mark_price"] = 10.285
    prices_10_1 = pd.DataFrame([{
        "stock_code": "sh.600001", "trade_date": pd.Timestamp("2026-06-04"),
        "open": 9.35, "high": 9.35, "low": 9.35, "close": 9.35,
        "volume": 1_000_000.0, "amount_cny": 50_000_000.0,
        "up_limit": 10.29, "down_limit": 8.42, "pct_change": 0.0, "split_ratio": 1.10,
    }])
    h_10_1, _, _, _ = settle_account(
        pd.DataFrame(), pd.DataFrame(), holdings_10_1, prices_10_1, cal, cfg,
        date="2026-06-04", cash=100_000.0,
    )
    assert int(h_10_1["shares"].iloc[0]) == 11_000

    # Case 3: 10-for-10 split with adj_factor only (no pct_change) must not crash or false-stop
    holdings_adj = pd.DataFrame([{
        "strategy_id": "s1", "strategy_version": "v1", "stock_code": "sh.600005",
        "entry_date": pd.Timestamp("2026-06-02"), "scheduled_exit_index": 5,
        "day_index": 1, "shares": 5_000, "entry_price": 20.0, "mark_price": 20.0,
        "peak_close": 20.0, "stop_loss_pct": 0.08, "trailing_stop_pct": 0.0,
        "capital_base_cny": 500_000.0, "exit_due": False, "exit_reason": "",
        "adj_factor": 1.0,
    }])
    prices_adj = pd.DataFrame([{
        "stock_code": "sh.600005", "trade_date": pd.Timestamp("2026-06-03"),
        "open": 10.0, "high": 10.0, "low": 10.0, "close": 10.0, "vwap": 10.0,
        "volume": 1_000_000.0, "amount_cny": 50_000_000.0,
        "up_limit": 11.0, "down_limit": 9.0, "adj_factor": 2.0,
    }])
    h_adj, _, _, snap_adj = settle_account(
        pd.DataFrame(), pd.DataFrame(), holdings_adj, prices_adj, cal, cfg,
        date="2026-06-03", cash=400_000.0,
    )
    assert int(h_adj["shares"].iloc[0]) == 10_000
    assert bool(h_adj["exit_due"].iloc[0]) is False
    assert snap_adj["equity_cny"] == pytest.approx(500_000.0, abs=1e-2)


# ---------------------------------------------------------------------------
# A03-05 (P1): execution/accounting.py supports exit_model="next_vwap"
# ---------------------------------------------------------------------------
def test_a03_05_execution_supports_exit_model_next_vwap() -> None:
    cfg = ExecutionConfig(
        one_way_cost=0.0,
        capital_base_cny=500_000.0,
        min_amount_cny=0.0,
        entry_model="next_vwap",
        exit_model="next_vwap",
        slippage_mode="fixed",
        fixed_slippage_bps=0.0,
        apply_slippage=False,
    )
    signals = pd.DataFrame([{
        "strategy_id": "s1", "strategy_version": "v1",
        "stock_code": "sz.000003", "signal_date": pd.Timestamp("2026-06-01"),
        "hold_days": 2, "target_weight": 1.0, "side": "long",
    }])
    prices = pd.DataFrame([
        {
            "stock_code": "sz.000003", "trade_date": pd.Timestamp("2026-06-01"),
            "open": 20.0, "high": 20.0, "low": 20.0, "close": 20.0, "vwap": 20.0,
            "volume": 1_000_000.0, "amount_cny": 20_000_000.0,
            "up_limit": 22.0, "down_limit": 18.0,
        },
        {
            "stock_code": "sz.000003", "trade_date": pd.Timestamp("2026-06-02"),
            "open": 20.0, "high": 20.0, "low": 20.0, "close": 20.0, "vwap": 20.0,
            "volume": 1_000_000.0, "amount_cny": 20_000_000.0,
            "up_limit": 22.0, "down_limit": 18.0,
        },
        # Exit day: vwap = 18.20 (tradable > down_limit 18.0), close = 18.00 (limit-down)
        {
            "stock_code": "sz.000003", "trade_date": pd.Timestamp("2026-06-03"),
            "open": 18.20, "high": 18.50, "low": 18.00, "close": 18.00, "vwap": 18.20,
            "volume": 1_000_000.0, "amount_cny": 18_200_000.0,
            "up_limit": 22.0, "down_limit": 18.0,
        },
        {
            "stock_code": "sz.000003", "trade_date": pd.Timestamp("2026-06-04"),
            "open": 16.50, "high": 16.50, "low": 16.50, "close": 16.50, "vwap": 16.50,
            "volume": 1_000_000.0, "amount_cny": 16_500_000.0,
            "up_limit": 19.8, "down_limit": 16.2,
        },
    ])
    ex = apply_execution(signals, prices, cfg)
    daily, ledger = daily_pnl(ex, prices)
    assert pd.Timestamp(ledger["exit_date"].iloc[0]) == pd.Timestamp("2026-06-03")
    assert float(daily["nav"].iloc[-1]) == pytest.approx(0.5 + 0.5 * (18.20 / 20.0), abs=1e-6)


# ---------------------------------------------------------------------------
# A03-06 (P1): min_commission_cny enforced in execution & forwarded in rebalance
# ---------------------------------------------------------------------------
def test_a03_06_min_commission_cny_applied_in_execution_and_forwarded() -> None:
    cfg = ExecutionConfig(
        one_way_cost=0.0015,
        capital_base_cny=500_000.0,
        min_amount_cny=0.0,
        slippage_mode="fixed",
        fixed_slippage_bps=0.0,
        apply_slippage=False,
        min_commission_cny=5.0,
    )
    # 1,000 CNY notional (weight=0.002): proportional 15bp = 1.50 CNY, must floor at 5.00 CNY (0.005 rate)
    signals = pd.DataFrame([{
        "strategy_id": "s1", "strategy_version": "v1",
        "stock_code": "sz.000002", "signal_date": pd.Timestamp("2026-06-01"),
        "hold_days": 1, "target_weight": 0.002, "side": "long",
    }])
    full_prices = pd.DataFrame([
        {
            "stock_code": "sz.000002", "trade_date": pd.Timestamp("2026-06-01"),
            "open": 10.0, "high": 10.0, "low": 10.0, "close": 10.0, "vwap": 10.0,
            "volume": 100_000.0, "amount_cny": 1_000_000.0, "up_limit": 11.0, "down_limit": 9.0,
        },
        {
            "stock_code": "sz.000002", "trade_date": pd.Timestamp("2026-06-02"),
            "open": 10.0, "high": 10.0, "low": 10.0, "close": 10.0, "vwap": 10.0,
            "volume": 100_000.0, "amount_cny": 1_000_000.0, "up_limit": 11.0, "down_limit": 9.0,
        },
        {
            "stock_code": "sz.000002", "trade_date": pd.Timestamp("2026-06-03"),
            "open": 10.0, "high": 10.0, "low": 10.0, "close": 10.0, "vwap": 10.0,
            "volume": 100_000.0, "amount_cny": 1_000_000.0, "up_limit": 11.0, "down_limit": 9.0,
        },
    ])
    ex = apply_execution(signals, full_prices, cfg)
    _, ledger = daily_pnl(ex, full_prices)
    expected_side_cost_w = 5.0 / 500_000.0
    assert float(ledger["entry_cost"].sum()) == pytest.approx(expected_side_cost_w, abs=1e-9)
    assert float(ledger["exit_cost"].sum()) == pytest.approx(expected_side_cost_w, abs=1e-9)

    # Also verify settle_netted_delta_orders forwards min_commission_cny into account_exec_cfg
    seen_cfgs: list[ExecutionConfig] = []
    pending = pd.DataFrame([{
        "strategy_id": "s1", "strategy_version": "v1", "stock_code": "sz.000002",
        "signal_date": pd.Timestamp("2026-06-01"), "hold_days": 2,
        "target_weight": 0.01, "weight": 0.01, "portfolio_weight": 0.01, "side": "long",
    }])
    import short_alpha_admission.paper.rebalance as reb_mod
    orig_apply = reb_mod.apply_execution

    def _spy_apply(df, p, c, calendar=None):
        seen_cfgs.append(c)
        return orig_apply(df, p, c, calendar=calendar)

    reb_mod.apply_execution = _spy_apply
    try:
        cal_06 = pd.DataFrame({"trade_date": pd.to_datetime(["2026-06-01", "2026-06-02", "2026-06-03"]), "is_open": 1})
        settle_netted_delta_orders(
            pending, full_prices, cal_06,
            sleeve_weights={"s1": 1.0},
            states={"s1": "ACTIVE"},
            prior_open_holdings=pd.DataFrame(),
            execution_config=cfg,
            total_capital_base_cny=500_000.0,
            settle_date="2026-06-02",
            paper_slippage_bps=5.0,
            apply_paper_fill_price_fn=lambda df, bps: df.assign(
                paper_fill_price=df["entry_price"], model_entry_price=df["entry_price"],
            ),
        )
    finally:
        reb_mod.apply_execution = orig_apply
    assert seen_cfgs and seen_cfgs[0].min_commission_cny == 5.0


# ---------------------------------------------------------------------------
# A03-07 (P1): plan_netted_delta_orders IEEE-754 floor epsilon prevents ghost SELL
# ---------------------------------------------------------------------------
def test_a03_07_plan_netted_delta_orders_no_ieee754_ghost_sell() -> None:
    equity = 497_954.371234567
    px = 10.10
    target_w = (100.0 * px) / equity
    while np.floor((target_w * equity) / px / 100.0) * 100.0 != 0.0:
        equity += 0.0001234567
        target_w = (100.0 * px) / equity
    target = pd.DataFrame([{"stock_code": "sz.000002", "target_weight": target_w}])
    current = pd.DataFrame([{"stock_code": "sz.000002", "portfolio_weight": target_w, "shares": 100}])
    prices = pd.DataFrame([{"stock_code": "sz.000002", "trade_date": pd.Timestamp("2026-06-03"), "close": px}])
    orders = plan_netted_delta_orders(
        target, current,
        capital_base_cny=equity, reference_prices=prices, lot_size=100,
    )
    assert orders.loc[0, "action"] == "HOLD"
    assert float(orders.loc[0, "order_shares"]) == 0.0


# ---------------------------------------------------------------------------
# A03-08 (P1): enhance_daily_pnl sleeve denominator & account_execution attribution
# ---------------------------------------------------------------------------
def test_a03_08_deviation_attribution_sleeve_denominator_and_non_nan() -> None:
    # 1. Sleeve capital denominator (250k sleeve inside 500k portfolio)
    pnl = pd.DataFrame([{
        "strategy_id": "s1", "trade_date": pd.Timestamp("2026-06-02"),
        "net_return": 0.01, "capital_base_cny": 250_000.0,
    }])
    execs = pd.DataFrame([{
        "strategy_id": "s1", "entry_date": pd.Timestamp("2026-06-02"),
        "can_enter": True, "filled_shares": 10_000,
        "model_entry_price": 10.0, "paper_fill_price": 10.005,
    }])
    enhanced = enhance_daily_pnl(pnl, execs, capital_base=500_000.0)
    # Slippage cost = 10,000 * 0.005 = 50 CNY; 50 / 250,000 = 0.0002 (NOT 50 / 500,000 = 0.0001)
    assert float(enhanced["paper_slippage_pnl_impact"].iloc[0]) == pytest.approx(0.0002, abs=1e-9)

    # 2. Account-execution mode without model_entry_price / backtest_pnl must not leave model_return all NaN
    acct_pnl = pd.DataFrame([{
        "strategy_id": "s1", "trade_date": pd.Timestamp("2026-06-02"),
        "net_return": 0.005,
    }])
    attr = paper_deviation_attribution(acct_pnl, paper_fills=pd.DataFrame())
    assert pd.notna(attr["model_return"].iloc[0])
    assert float(attr["model_return"].iloc[0]) == pytest.approx(0.005, abs=1e-9)


# ---------------------------------------------------------------------------
# A03-09 (P1): ETF limit-up block, no odd-lot partial sell, cash sweep fee conservation
# ---------------------------------------------------------------------------
def test_a03_09_etf_limit_up_odd_lot_sell_and_cash_sweep_conservation() -> None:
    # 1. Limit-up locked ETF must be BLOCKED
    scaled = pd.DataFrame([{
        "effective_date": pd.Timestamp("2026-06-02"),
        "security_code": "510300.SH",
        "requested_weight": 0.20,
        "contributing_strategy_count": 1,
    }])
    snap = pd.DataFrame([{
        "trade_date": pd.Timestamp("2026-06-02"),
        "security_code": "510300.SH",
        "price": 5.50,
        "up_limit": 5.50,
        "down_limit": 4.50,
        "adv20_cny": 500_000_000.0,
        "premium": 0.001,
        "is_suspended": False,
        "policy_allowed": True,
        "history_ok": True,
    }])
    feas = project_etf_feasibility(scaled, snap, effective_date="2026-06-02")
    assert feas.targets.loc[0, "status"] == "BLOCKED"
    assert float(feas.targets.loc[0, "feasible_weight"]) == 0.0
    assert "LIMIT_UP_LOCKED" in str(feas.targets.loc[0, "reason_codes"])

    # 2. Holding 150 shares and targeting 100 shares must NOT emit illegal SELL 50
    target_w = pd.DataFrame([{"security_code": "510300.SH", "feasible_weight": 0.01}])
    current_h = pd.DataFrame([{"security_code": "510300.SH", "shares": 150, "weight": 0.015}])
    orders = plan_etf_netted_delta_orders(
        target_w, current_h,
        reference_prices={"510300.SH": 5.0}, capital_base_cny=50_000.0, lot_size=100,
    )
    assert float(orders.loc[0, "order_shares"]) % 100 == 0
    assert orders.loc[0, "action"] == "HOLD"

    # 3. replay_dynamic_cash_sweep must deduct fee from swept_notional_cny
    dates = pd.bdate_range("2026-06-01", periods=3)
    closes = pd.DataFrame({"511880.SH": [100.0, 100.0, 100.0]}, index=dates)
    market = Market(
        opens=closes, closes=closes,
        amount=pd.DataFrame({"511880.SH": [1e9] * 3}, index=dates),
        premium=pd.DataFrame(0.0, index=dates, columns=["511880.SH"]),
        benchmarks=pd.DataFrame(index=dates),
    )
    ledger = pd.DataFrame({
        "opening_equity_cny": [100_000.0] * 3,
        "equity_cny": [100_000.0] * 3,
        "cash_cny": [100_000.0] * 3,
        "buy_notional_cny": [0.0] * 3,
        "fees_cny": [0.0] * 3,
        "net_return": [0.0] * 3,
    }, index=dates)
    res = replay_dynamic_cash_sweep(ledger, market, dates, min_cash_buffer_ratio=0.10, one_way_cost_bps=10.0)
    # Day 0 sweeps 90,000 -> fee = 90.0 -> swept_notional_cny must reflect fee deduction (89,910.0), not 90,000.0
    assert float(res["swept_notional_cny"].iloc[0]) < 90_000.0
    assert float(res["swept_notional_cny"].iloc[0]) == pytest.approx(
        90_000.0 - float(res["sweep_fee_cny"].iloc[0]), abs=1e-6,
    )
