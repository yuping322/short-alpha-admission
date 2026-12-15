"""Adversarial regression tests for Audit 07 (A-share microstructure & 500k live friction).

Covers confirmed bugs:
- A07-01: STAR CDR (sh.689xxx) & BSE (bj.43/83/87/88/92xxxx) lot/increment & board blocking.
- A07-02: Tick-based limit-lock tolerance (high-price stocks) & NaN down_limit IPO guard.
- A07-03: ETF odd-lot delta lot-flooring & stock odd-lot full-liquidation cleanup.
- A07-04: Simulator min_commission_cny, settle_netted_delta_orders config preservation,
          and optional additive sell_stamp_duty_rate.
- A07-05: ETF netted delta weight_deadband & min_order_notional_cny dust guard.
- A07-06: concentrate_signals_for_capital drops all-unaffordable sleeves to cash.
- A07-07: SSE ex-date bonus/transfer share T+1 sell lock & explicit split_ratio support.
- A07-09: OVERSEAS_ETF_CODES includes 513050.SH, T+0 ETF classification, & sweep T+0 guard.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.etf.book_comparison import replay_dynamic_cash_sweep
from short_alpha_admission.etf.defense import Market
from short_alpha_admission.etf.execution import (
    OVERSEAS_ETF_CODES,
    plan_etf_netted_delta_orders,
)
from short_alpha_admission.execution.accounting import _exit_tradable
from short_alpha_admission.execution.simulator import (
    ExecutionConfig,
    apply_execution,
    round_entry_shares,
)
from short_alpha_admission.paper.account import settle_account
from short_alpha_admission.paper.rebalance import (
    concentrate_signals_for_capital,
    plan_netted_delta_orders,
    settle_netted_delta_orders,
)


def _calendar() -> pd.DataFrame:
    return pd.DataFrame({"trade_date": [pd.Timestamp("2025-01-02"), pd.Timestamp("2025-01-03")]})


def _single_day_prices(
    stock_code: str,
    *,
    open_p: float,
    close_p: float,
    up_limit: float = np.nan,
    down_limit: float = np.nan,
    volume: float = 1_000_000.0,
    amount_cny: float = 100_000_000.0,
) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "stock_code": stock_code,
                "trade_date": pd.Timestamp("2025-01-02"),
                "open": close_p,
                "close": close_p,
                "vwap": close_p,
                "volume": volume,
                "amount_cny": amount_cny,
                "up_limit": up_limit,
                "down_limit": down_limit,
                "is_st_static": False,
            },
            {
                "stock_code": stock_code,
                "trade_date": pd.Timestamp("2025-01-03"),
                "open": open_p,
                "close": close_p,
                "vwap": open_p,
                "volume": volume,
                "amount_cny": amount_cny,
                "up_limit": up_limit,
                "down_limit": down_limit,
                "is_st_static": False,
            },
        ]
    )


# ── A07-01: STAR sh.689xxx & BSE bj.* ────────────────────────────────────────


def test_a07_01_round_entry_shares_star_689_and_bse() -> None:
    shares = pd.Series([199.0, 237.8, 99.0, 153.6, 250.9])
    codes = pd.Series(["sh.689009", "sh.689009", "bj.832566", "bj.920001", "sh.600519"])
    rounded = round_entry_shares(shares, codes, lot_size=100)
    assert list(rounded) == [0.0, 237.0, 0.0, 153.0, 200.0]


def test_a07_01_block_star_689_and_bse_board() -> None:
    prices = pd.concat(
        [
            _single_day_prices("sh.689009", open_p=40.0, close_p=40.0, up_limit=48.0, down_limit=32.0),
            _single_day_prices("bj.920001", open_p=20.0, close_p=20.0, up_limit=26.0, down_limit=14.0),
        ],
        ignore_index=True,
    )
    signals = pd.DataFrame(
        [
            {
                "strategy_id": "s1",
                "strategy_version": "v1",
                "signal_date": pd.Timestamp("2025-01-02"),
                "stock_code": "sh.689009",
                "target_weight": 0.1,
                "hold_days": 5,
                "side": "long",
            },
            {
                "strategy_id": "s1",
                "strategy_version": "v1",
                "signal_date": pd.Timestamp("2025-01-02"),
                "stock_code": "bj.920001",
                "target_weight": 0.1,
                "hold_days": 5,
                "side": "long",
            },
        ]
    )
    cfg = ExecutionConfig(
        capital_base_cny=500_000.0,
        block_star_board=True,
        block_bj_board=True,
        apply_slippage=False,
    )
    res = apply_execution(signals, prices, cfg).set_index("stock_code")
    assert not bool(res.loc["sh.689009", "can_enter"])
    assert res.loc["sh.689009", "reject_reason"] == "STAR_BOARD"
    assert not bool(res.loc["bj.920001", "can_enter"])
    assert res.loc["bj.920001", "reject_reason"] == "BJ_BOARD"


def test_a07_01_rebalance_star_689_and_bse_increment() -> None:
    targets = pd.DataFrame(
        [
            {"strategy_id": "s1", "stock_code": "sh.689009", "target_weight": 0.02},  # 10,000 / 40 = 250 shares
            {"strategy_id": "s1", "stock_code": "bj.832566", "target_weight": 0.01},  # 5,000 / 32 = 156 shares
        ]
    )
    orders = plan_netted_delta_orders(
        targets,
        current_holdings=None,
        capital_base_cny=500_000.0,
        reference_prices={"sh.689009": 40.0, "bj.832566": 32.0},
    ).set_index("stock_code")
    assert orders.loc["sh.689009", "order_shares"] == 250.0
    assert orders.loc["bj.832566", "order_shares"] == 156.0


# ── A07-02: Tick-based limit-lock tolerance & NaN down_limit ─────────────────


def test_a07_02_high_price_stock_not_falsely_limit_locked() -> None:
    # Kweichow Moutai: open=1648.50 vs up_limit=1650.00 (150 ticks below limit, NOT locked).
    prices = _single_day_prices("sh.600519", open_p=1648.50, close_p=1640.0, up_limit=1650.00, down_limit=1350.00)
    signals = pd.DataFrame(
        [
            {
                "strategy_id": "s1",
                "strategy_version": "v1",
                "signal_date": pd.Timestamp("2025-01-02"),
                "stock_code": "sh.600519",
                "target_weight": 0.50,
                "hold_days": 1,
                "side": "long",
            }
        ]
    )
    cfg = ExecutionConfig(capital_base_cny=500_000.0, entry_model="next_open", apply_slippage=False)
    res = apply_execution(signals, prices, cfg)
    assert bool(res.iloc[0]["can_enter"]), f"falsely rejected: {res.iloc[0]['reject_reason']}"
    # Exit check at 1351.00 vs down_limit=1350.00 (100 ticks above limit-down, MUST be exitable).
    bar = {"_has_market_bar": True, "volume": 10000.0, "close": 1351.00, "down_limit": 1350.00}
    assert _exit_tradable(bar, side="long", block_limit_down=True, block_suspended=True)


def test_a07_02_internal_transfer_survives_nan_down_limit_ipo_day() -> None:
    prior = pd.DataFrame(
        [
            {
                "strategy_id": "s1",
                "strategy_version": "v1",
                "tranche_id": "t1",
                "stock_code": "sh.600001",
                "industry": "tech",
                "entry_date": pd.Timestamp("2025-01-02"),
                "hold_days": 1,
                "day_index": 0,
                "shares": 1000,
                "entry_price": 10.0,
                "mark_price": 10.0,
                "peak_close": 10.0,
                "capital_base_cny": 100_000.0,
                "exit_due": True,
                "exit_reason": "HOLD_EXPIRED",
            }
        ]
    )
    orders = pd.DataFrame(
        [
            {
                "signal_date": pd.Timestamp("2025-01-02"),
                "stock_code": "sh.600001",
                "industry": "tech",
                "action": "HOLD",
                "order_shares": 0,
                "order_notional": 0.0,
                "target_weight": 0.0,
                "add_shares": 1000,
                "liquidate": False,
            }
        ]
    )
    allocations = pd.DataFrame(
        [
            {
                "strategy_id": "s2",
                "strategy_version": "v1",
                "tranche_id": "t2",
                "stock_code": "sh.600001",
                "industry": "tech",
                "hold_days": 5,
                "capital_base_cny": 100_000.0,
                "feasible_portfolio_weight": 0.2,
            }
        ]
    )
    prices = _single_day_prices("sh.600001", open_p=12.0, close_p=12.5, up_limit=np.nan, down_limit=np.nan)
    cfg = ExecutionConfig(capital_base_cny=100_000.0, entry_model="next_open", apply_slippage=False)
    positions, _, _, _ = settle_account(
        orders,
        allocations,
        prior,
        prices,
        _calendar(),
        cfg,
        date="2025-01-03",
        cash=50_000.0,
    )
    # Internal transfer of 1000 shares from s1 to s2 must succeed despite NaN down_limit.
    s2_lots = positions[positions["strategy_id"] == "s2"]
    assert int(s2_lots["shares"].sum()) == 1000


# ── A07-03: ETF odd-lot delta flooring & stock odd-lot cleanup ───────────────


def test_a07_03_etf_odd_lot_delta_never_emits_sub_lot_buy_or_partial_sell() -> None:
    # Holding 150 shares (post-split odd lot) of 510300.SH at px=4.0; target=200 shares -> raw delta=+50 (ILLEGAL BUY!).
    targets = pd.DataFrame([{"effective_date": pd.Timestamp("2025-01-03"), "security_code": "510300.SH", "target_weight": 0.0016}])
    holdings = pd.DataFrame([{"security_code": "510300.SH", "shares": 150.0}])
    orders = plan_etf_netted_delta_orders(
        targets,
        holdings,
        capital_base_cny=500_000.0,
        reference_prices={"510300.SH": 4.0},
        lot_size=100,
    )
    row = orders.iloc[0]
    assert row["order_shares"] % 100 == 0
    assert row["action"] == "HOLD"


def test_a07_03_stock_odd_lot_liquidated_when_target_shares_zero() -> None:
    # Holding 50 odd-lot shares of sh.600000 at px=10.0; tiny positive target yields t_shares=0.
    targets = pd.DataFrame([{"strategy_id": "s1", "stock_code": "sh.600000", "target_weight": 0.001}])  # 500 CNY < 1000 CNY
    holdings = pd.DataFrame([{"stock_code": "sh.600000", "weight": 0.001, "shares": 50.0}])
    orders = plan_netted_delta_orders(
        targets,
        holdings,
        capital_base_cny=500_000.0,
        reference_prices={"sh.600000": 10.0},
        min_order_notional_cny=2000.0,
    )
    row = orders.iloc[0]
    assert row["action"] == "SELL"
    assert row["order_shares"] == 50.0


# ── A07-04: min_commission_cny in simulator, rebalance, & stamp duty ─────────


def test_a07_04_simulator_applies_min_commission_and_stamp_duty() -> None:
    prices = _single_day_prices("sh.600000", open_p=10.0, close_p=10.0, up_limit=11.0, down_limit=9.0)
    signals = pd.DataFrame(
        [
            {
                "strategy_id": "s1",
                "strategy_version": "v1",
                "signal_date": pd.Timestamp("2025-01-02"),
                "stock_code": "sh.600000",
                "target_weight": 0.004,  # 2,000 CNY notional -> 200 shares
                "hold_days": 1,
                "side": "long",
            }
        ]
    )
    cfg = ExecutionConfig(
        capital_base_cny=500_000.0,
        one_way_cost=0.00025,
        min_commission_cny=5.0,
        sell_stamp_duty_rate=0.0005,
        apply_slippage=False,
    )
    res = apply_execution(signals, prices, cfg)
    # 2,000 * 0.00025 = 0.50 CNY -> floored to 5.0 CNY; entry_cost = 5.0 / 500_000 = 1e-5
    assert res.iloc[0]["entry_cost"] == pytest.approx(5.0 / 500_000.0)
    # Exit: 5.0 CNY min comm + 2,000 * 0.0005 (1.0 CNY stamp duty) = 6.0 CNY
    assert res.iloc[0]["exit_cost"] == pytest.approx(6.0 / 500_000.0)


def test_a07_04_settle_netted_delta_orders_preserves_min_commission_and_ma_stop() -> None:
    prices = _single_day_prices("sh.600000", open_p=10.0, close_p=10.0, up_limit=11.0, down_limit=9.0)
    pending = pd.DataFrame(
        [
            {
                "strategy_id": "s1",
                "strategy_version": "v1",
                "signal_date": pd.Timestamp("2025-01-02"),
                "stock_code": "sh.600000",
                "target_weight": 0.004,
                "hold_days": 1,
                "side": "long",
            }
        ]
    )
    cfg = ExecutionConfig(
        capital_base_cny=500_000.0,
        one_way_cost=0.00025,
        min_commission_cny=5.0,
        ma_stop_window=20,
        apply_slippage=False,
    )
    res = settle_netted_delta_orders(
        pending,
        prices,
        _calendar(),
        cfg,
        sleeve_weights={"s1": 1.0},
        states={"s1": "ACTIVE"},
        prior_open_holdings=None,
        total_capital_base_cny=500_000.0,
        paper_slippage_bps=0.0,
        settle_date="2025-01-03",
        apply_paper_fill_price_fn=lambda df, bps: df,
    )
    assert res.iloc[0]["entry_cost"] == pytest.approx(5.0 / 500_000.0)
    assert int(res.iloc[0]["ma_stop_window"]) == 20


def test_a07_04_settle_account_adds_sell_stamp_duty_above_min_commission() -> None:
    prior = pd.DataFrame(
        [
            {
                "strategy_id": "s1",
                "strategy_version": "v1",
                "tranche_id": "t1",
                "stock_code": "sh.600000",
                "industry": "bank",
                "entry_date": pd.Timestamp("2025-01-02"),
                "hold_days": 1,
                "day_index": 0,
                "shares": 200,
                "entry_price": 10.0,
                "mark_price": 10.0,
                "peak_close": 10.0,
                "capital_base_cny": 100_000.0,
                "exit_due": True,
                "exit_reason": "HOLD_EXPIRED",
            }
        ]
    )
    orders = pd.DataFrame(
        [
            {
                "signal_date": pd.Timestamp("2025-01-02"),
                "stock_code": "sh.600000",
                "industry": "bank",
                "action": "SELL",
                "order_shares": 200,
                "order_notional": 2000.0,
                "add_shares": 0,
                "target_weight": 0.02,
                "liquidate": True,
            }
        ]
    )
    prices = _single_day_prices("sh.600000", open_p=10.0, close_p=10.0, up_limit=11.0, down_limit=9.0)
    cfg = ExecutionConfig(
        capital_base_cny=100_000.0,
        entry_model="next_open",
        one_way_cost=0.00025,
        min_commission_cny=5.0,
        sell_stamp_duty_rate=0.0005,
        fixed_slippage_bps=0.0,
        apply_slippage=False,
    )
    _, _, _, ledger = settle_account(
        orders,
        pd.DataFrame(),
        prior,
        prices,
        _calendar(),
        cfg,
        date="2025-01-03",
        cash=50_000.0,
    )
    # 2,000 CNY sell: 5.0 min comm + 1.0 stamp duty = 6.0 CNY total exit fee
    assert ledger["fees_cny"] == pytest.approx(6.0)


# ── A07-05: ETF weight_deadband & min_order_notional_cny ─────────────────────


def test_a07_05_etf_plan_suppresses_dust_and_deadband_rebalances() -> None:
    # Current 10,000 shares (40,000 CNY = 8%), target 8.2% (41,000 CNY -> +1,000 CNY dust buy)
    targets = pd.DataFrame(
        [
            {"effective_date": pd.Timestamp("2025-01-03"), "security_code": "510300.SH", "target_weight": 0.082},
            {"effective_date": pd.Timestamp("2025-01-03"), "security_code": "518880.SH", "target_weight": 0.0},
        ]
    )
    holdings = pd.DataFrame(
        [
            {"security_code": "510300.SH", "shares": 10_000.0},
            {"security_code": "518880.SH", "shares": 200.0},  # 1,000 CNY full liquidation must NOT be suppressed
        ]
    )
    orders = plan_etf_netted_delta_orders(
        targets,
        holdings,
        capital_base_cny=500_000.0,
        reference_prices={"510300.SH": 4.0, "518880.SH": 5.0},
        min_order_notional_cny=2_000.0,
        weight_deadband=0.005,
    ).set_index("security_code")
    assert orders.loc["510300.SH", "action"] == "HOLD"
    assert orders.loc["510300.SH", "order_shares"] == 0.0
    assert orders.loc["518880.SH", "action"] == "SELL"
    assert orders.loc["518880.SH", "order_shares"] == 200.0


# ── A07-06: concentrate_signals_for_capital drops all-unaffordable to cash ───


def test_a07_06_concentrate_signals_drops_all_unaffordable_to_cash() -> None:
    # 500k account, 100k sleeve budget, only candidate is Moutai at 1,650 CNY (165k / lot > 100k)
    signals = pd.DataFrame(
        [
            {
                "signal_date": pd.Timestamp("2025-01-02"),
                "stock_code": "sh.600519",
                "target_weight": 1.0,
                "score": 1.0,
            }
        ]
    )
    out = concentrate_signals_for_capital(
        signals,
        sleeve_budget_cny=100_000.0,
        min_position_notional_cny=20_000.0,
        reference_prices={"sh.600519": 1650.0},
    )
    assert out.empty


# ── A07-07: SSE ex-date bonus share T+1 lock & explicit split_ratio ──────────


def test_a07_07_sse_bonus_shares_not_sellable_on_ex_date_while_szse_sellable() -> None:
    # 10-for-10 bonus issue (2x shares): ex-date raw close drops from 20 -> 10 with pct_change=0.0%.
    def _run_ex_date_liquidation(code: str) -> tuple[pd.DataFrame, dict[str, float]]:
        prior = pd.DataFrame(
            [
                {
                    "strategy_id": "s1",
                    "strategy_version": "v1",
                    "tranche_id": "t1",
                    "stock_code": code,
                    "industry": "tech",
                    "entry_date": pd.Timestamp("2025-01-02"),
                    "hold_days": 1,
                    "day_index": 0,
                    "shares": 1000,
                    "entry_price": 20.0,
                    "mark_price": 20.0,
                    "peak_close": 20.0,
                    "capital_base_cny": 100_000.0,
                    "exit_due": True,
                    "exit_reason": "HOLD_EXPIRED",
                }
            ]
        )
        orders = pd.DataFrame(
            [
                {
                    "signal_date": pd.Timestamp("2025-01-02"),
                    "stock_code": code,
                    "industry": "tech",
                    "action": "SELL",
                    "order_shares": 1000,
                    "order_notional": 10000.0,
                    "add_shares": 0,
                    "target_weight": 0.1,
                    "liquidate": True,
                }
            ]
        )
        prices = _single_day_prices(code, open_p=10.0, close_p=10.0, up_limit=11.0, down_limit=9.0)
        prices["pct_change"] = [0.0, 0.0]
        cfg = ExecutionConfig(capital_base_cny=100_000.0, entry_model="next_open", one_way_cost=0.0, apply_slippage=False)
        positions, _, _, ledger = settle_account(
            orders,
            pd.DataFrame(),
            prior,
            prices,
            _calendar(),
            cfg,
            date="2025-01-03",
            cash=50_000.0,
        )
        return positions, ledger

    sh_pos, sh_ledger = _run_ex_date_liquidation("sh.600000")
    # SSE: only original 1,000 shares are sellable on ex-date; 1,000 bonus shares remain locked until R+2.
    assert int(sh_pos["shares"].sum()) == 1000
    assert sh_ledger["sell_notional_cny"] == pytest.approx(10_000.0)

    sz_pos, sz_ledger = _run_ex_date_liquidation("sz.000001")
    # SZSE: bonus shares list on ex-date (R+1), so full 2,000 shares can be liquidated.
    assert sz_pos.empty
    assert sz_ledger["sell_notional_cny"] == pytest.approx(20_000.0)


def test_a07_07_explicit_split_ratio_handles_10_for_1_split() -> None:
    # 10-for-1 split (ratio=1.10 < 1.18 heuristic): explicit split_ratio=1.10 must adjust shares to 1,100.
    prior = pd.DataFrame(
        [
            {
                "strategy_id": "s1",
                "strategy_version": "v1",
                "tranche_id": "t1",
                "stock_code": "sz.000001",
                "industry": "bank",
                "entry_date": pd.Timestamp("2025-01-02"),
                "hold_days": 5,
                "day_index": 0,
                "shares": 1000,
                "entry_price": 11.0,
                "mark_price": 11.0,
                "peak_close": 11.0,
                "capital_base_cny": 100_000.0,
                "exit_due": False,
                "exit_reason": "",
            }
        ]
    )
    prices = _single_day_prices("sz.000001", open_p=10.0, close_p=10.0, up_limit=11.0, down_limit=9.0)
    prices["pct_change"] = [0.0, 0.0]
    prices["split_ratio"] = [1.0, 1.10]
    cfg = ExecutionConfig(capital_base_cny=100_000.0, entry_model="next_open", one_way_cost=0.0, apply_slippage=False)
    positions, _, _, _ = settle_account(
        pd.DataFrame(),
        pd.DataFrame(),
        prior,
        prices,
        _calendar(),
        cfg,
        date="2025-01-03",
        cash=50_000.0,
    )
    assert int(positions.iloc[0]["shares"]) == 1100


# ── A07-09: OVERSEAS_ETF_CODES, T+0 classification, & sweep T+0 guard ────────


def test_a07_09_overseas_etf_codes_includes_513050_and_t0_classification() -> None:
    from short_alpha_admission.etf.execution import T0_ETF_CODES, is_t0_etf

    assert "513050.SH" in OVERSEAS_ETF_CODES
    assert "513050.SH" in T0_ETF_CODES
    assert is_t0_etf("511880.SH")
    assert is_t0_etf("518880.SH")
    assert is_t0_etf("513100.SH")
    assert not is_t0_etf("510300.SH")
    assert not is_t0_etf("159915.SZ")


def test_a07_09_dynamic_cash_sweep_rejects_t1_equity_etf() -> None:
    dates = pd.bdate_range("2025-01-02", periods=3)
    ledger = pd.DataFrame(
        {
            "opening_equity_cny": [500_000.0] * 3,
            "equity_cny": [500_000.0] * 3,
            "cash_cny": [400_000.0] * 3,
            "buy_notional_cny": [0.0] * 3,
            "fees_cny": [0.0] * 3,
            "net_return": [0.0] * 3,
        },
        index=dates,
    )
    closes = pd.DataFrame({"510300.SH": [4.0, 4.02, 4.04]}, index=dates)
    market = Market(opens=closes, closes=closes, amount=closes * 1e8, premium=closes * 0.0, benchmarks=closes)
    with pytest.raises(ValueError, match="T\\+0"):
        replay_dynamic_cash_sweep(ledger, market, dates, sweep_codes=("510300.SH",))
