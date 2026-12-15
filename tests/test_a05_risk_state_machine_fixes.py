"""Adversarial regression tests for A05 P0/P1 risk-control & state-machine fixes."""
from __future__ import annotations


import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.config.runtime import StyleBucketLimit
from short_alpha_admission.control.allocation import AllocationDecision, allocation_ledger
from short_alpha_admission.etf.defense import Market, _premium, _risk_parity, build_targets
from short_alpha_admission.etf.panic_sniper import build_etf_panic_sniper_targets
from short_alpha_admission.etf.sources import PANIC_SNIPER_UNIVERSE, UNIVERSE
from short_alpha_admission.execution.risk import (
    attach_pit_industry,
    attach_pit_style_metrics,
    project_account_intents,
)
from short_alpha_admission.execution.simulator import ExecutionConfig
from short_alpha_admission.paper.account import plan_account, settle_account
from short_alpha_admission.paper.rebalance import (
    cap_sparse_sleeve_weights,
    concentrate_signals_for_capital,
)


class _CompactProvider:
    def __init__(self, tables: dict[str, pd.DataFrame]):
        self._tables = tables

    def read(self, name: str, req) -> pd.DataFrame:
        df = self._tables.get(name, pd.DataFrame()).copy()
        if df.empty:
            return df
        if "trade_date" in df.columns:
            dt = pd.to_datetime(df["trade_date"])
            if getattr(req, "start", None):
                df = df[dt >= pd.Timestamp(req.start)]
                dt = pd.to_datetime(df["trade_date"])
            if getattr(req, "end", None):
                df = df[dt <= pd.Timestamp(req.end)]
        if getattr(req, "stock_codes", None) and "stock_code" in df.columns:
            df = df[df["stock_code"].isin(set(req.stock_codes))]
        return df.reset_index(drop=True)


# --------------------------------------------------------------------------------------
# A05-01: Locked limit-down exit_due holding must stay in budget & unsellable_codes
# --------------------------------------------------------------------------------------
def test_a05_01_plan_account_respects_unsellable_locked_exit_due_holding() -> None:
    dates = pd.bdate_range("2026-05-04", periods=3)
    holdings = pd.DataFrame([{
        "stock_code": "sz.000001", "industry": "Tech", "strategy_id": "S1",
        "strategy_version": "v1", "tranche_id": "T0", "signal_date": dates[0],
        "entry_date": dates[0], "hold_days": 10, "day_index": 1, "shares": 10_000,
        "entry_price": 20.0, "mark_price": 18.0, "peak_close": 20.0,
        "capital_base_cny": 250_000.0, "exit_due": True, "exit_reason": "STOP_LOSS",
        "portfolio_weight": 0.40, "stop_loss_pct": 0.05, "trailing_stop_pct": 0.0,
    }])
    # New targets ask for 0.70 across other stocks; locked sz.000001 occupies 0.40 -> total would be 1.10!
    targets = pd.DataFrame([
        {"signal_date": dates[1], "stock_code": "sz.000002", "industry": "Bank", "feasible_weight": 0.40, "contributing_strategy_count": 1},
        {"signal_date": dates[1], "stock_code": "sz.000003", "industry": "Med", "feasible_weight": 0.30, "contributing_strategy_count": 1},
    ])
    ref_px = {"sz.000001": 18.0, "sz.000002": 10.0, "sz.000003": 10.0}
    orders = plan_account(
        targets, holdings, ref_px, equity=450_000.0,
        signal_date=str(dates[1].date()), entry_date=dates[2],
        block_b_share=False, block_star_board=False,
        unsellable_codes={"sz.000001"},
    )
    a_row = orders.loc[orders["stock_code"] == "sz.000001"].iloc[0]
    assert a_row["action"] == "HOLD"
    assert a_row["reason"] == "UNSELLABLE_LOCKED"
    # Planned total target weight (including locked 0.40) must never exceed 1.0
    assert float(orders["target_weight"].sum()) <= 1.0 + 1e-9


# --------------------------------------------------------------------------------------
# A05-02: Cross-strategy STOP_LOSS must NOT be bypassed via INTERNAL_TRANSFER
# --------------------------------------------------------------------------------------
def test_a05_02_stop_loss_cannot_be_absorbed_by_other_strategy_internal_transfer() -> None:
    dates = pd.bdate_range("2026-05-04", periods=3)
    cal = pd.DataFrame({"trade_date": dates})
    prices = pd.DataFrame([
        {"stock_code": "sz.000002", "trade_date": d, "open": 10.0, "high": 10.2, "low": 9.8,
         "close": 10.0, "vwap": 10.0, "volume": 5_000_000.0, "amount_cny": 50_000_000.0,
         "up_limit": 11.0, "down_limit": 9.0, "is_st_static": False}
        for d in dates
    ])
    h_stop = pd.DataFrame([{
        "stock_code": "sz.000002", "strategy_id": "S1", "strategy_version": "v1",
        "tranche_id": "T0", "signal_date": dates[0], "entry_date": dates[0],
        "hold_days": 10, "day_index": 1, "shares": 5_000, "entry_price": 12.0,
        "mark_price": 10.0, "peak_close": 12.0, "capital_base_cny": 250_000.0,
        "exit_due": True, "exit_reason": "STOP_LOSS", "industry": "Bank",
        "stop_loss_pct": 0.05, "trailing_stop_pct": 0.0, "portfolio_weight": 0.10,
    }])
    s2_buy = pd.DataFrame([{
        "strategy_id": "S2", "strategy_version": "v1", "tranche_id": "T2",
        "stock_code": "sz.000002", "signal_date": dates[1],
        "feasible_portfolio_weight": 0.10, "target_weight": 0.20,
        "industry": "Bank", "hold_days": 5, "stop_loss_pct": 0.05,
        "trailing_stop_pct": 0.0, "capital_base_cny": 250_000.0,
    }])
    pt = pd.DataFrame([{"signal_date": dates[1], "stock_code": "sz.000002", "industry": "Bank", "feasible_weight": 0.10, "contributing_strategy_count": 1}])
    orders = plan_account(
        pt, h_stop, prices[prices["trade_date"] == dates[1]], equity=500_000.0,
        signal_date=str(dates[1].date()), entry_date=dates[2],
        block_b_share=False, block_star_board=False,
    )
    exec_cfg = ExecutionConfig(
        one_way_cost=0.001, capital_base_cny=500_000.0, min_amount_cny=1e6,
        max_open_gap=0.05, participation_rate=0.05, entry_model="next_open",
        stop_loss_pct=0.05, trailing_stop_pct=0.0,
    )
    _, _, fills, _ = settle_account(
        orders, s2_buy, h_stop, prices, cal, exec_cfg,
        date=str(dates[2].date()), cash=450_000.0,
    )
    assert int(fills["internal_shares"].sum()) == 0


# --------------------------------------------------------------------------------------
# A05-03: concentrate_signals_for_capital must enforce max_single_stock_notional_cny
# --------------------------------------------------------------------------------------
def test_a05_03_concentrate_signals_enforces_max_single_stock_notional_after_renorm() -> None:
    sig_15 = pd.DataFrame([
        {"signal_date": "2026-05-04", "stock_code": f"sz.0000{i:02d}", "target_weight": 1.0 / 15.0, "score": 100 - i}
        for i in range(1, 16)
    ])
    # 14 stocks unaffordable (300 CNY/share), only 1 stock affordable (10 CNY)
    ref_px = {f"sz.0000{i:02d}": (10.0 if i == 15 else 300.0) for i in range(1, 16)}
    out = concentrate_signals_for_capital(
        sig_15,
        sleeve_budget_cny=75_000.0,
        min_position_notional_cny=25_000.0,
        reference_prices=ref_px,
        max_single_stock_notional_cny=10_000.0,
    )
    # Single-stock notional must not exceed 10,000 CNY (target_weight <= 10,000 / 75,000)
    assert float(out["target_weight"].max()) * 75_000.0 <= 10_000.0 + 1e-6


# --------------------------------------------------------------------------------------
# A05-04: cap_sparse_sleeve_weights without top_n must cap 2-stock sparse firing
# --------------------------------------------------------------------------------------
def test_a05_04_cap_sparse_sleeve_weights_caps_two_stock_sparse_without_top_n() -> None:
    sig_2 = pd.DataFrame([
        {"signal_date": "2026-05-04", "stock_code": "sz.000001", "target_weight": 0.50},
        {"signal_date": "2026-05-04", "stock_code": "sz.000002", "target_weight": 0.50},
    ])
    capped = cap_sparse_sleeve_weights(sig_2, sleeve_allocation=0.20, top_n=None)
    port_weights = capped["target_weight"] * 0.20
    assert float(port_weights.max()) <= 0.015 + 1e-9


# --------------------------------------------------------------------------------------
# A05-05: Compact change-event industry_pit + partial missing-label per-row fail-closed
# --------------------------------------------------------------------------------------
def test_a05_05_compact_industry_pit_and_single_missing_stock_does_not_crash_account() -> None:
    # 1. Compact change-event table (event on 2025-01-02, queried on 2026-05-04)
    ind_compact = pd.DataFrame([
        {"stock_code": "sz.000001", "trade_date": "2025-01-02", "industry_l2": "Tech"},
        {"stock_code": "sz.000002", "trade_date": "2025-01-02", "industry_l2": "Bank"},
    ])
    h = pd.DataFrame([
        {"strategy_id": "S1", "stock_code": "sz.000001", "trade_date": "2026-05-04", "signal_date": "2026-05-04", "target_weight": 0.4},
        {"strategy_id": "S1", "stock_code": "sz.000002", "trade_date": "2026-05-04", "signal_date": "2026-05-04", "target_weight": 0.4},
        {"strategy_id": "S1", "stock_code": "sz.000099", "trade_date": "2026-05-04", "signal_date": "2026-05-04", "target_weight": 0.2},
    ])
    attached = attach_pit_industry(h, _CompactProvider({"industry_pit": ind_compact}))
    assert attached.loc[attached["stock_code"] == "sz.000001", "industry"].iloc[0] == "Tech"
    assert attached.loc[attached["stock_code"] == "sz.000002", "industry"].iloc[0] == "Bank"
    assert pd.isna(attached.loc[attached["stock_code"] == "sz.000099", "industry"].iloc[0])
    assert attached.loc[attached["stock_code"] == "sz.000099", "industry_data_issue"].iloc[0] != ""

    # 2. 1 missing industry stock fails closed to 0.0 without crashing the 2 valid stocks
    proj, _ = project_account_intents(
        attached, {"S1": 0.5}, max_total_weight=1.0, max_single_name_weight=0.25, max_industry_weight=0.25,
    )
    by_code = proj.set_index("stock_code")["feasible_portfolio_weight"]
    assert by_code["sz.000099"] == pytest.approx(0.0)
    assert by_code["sz.000001"] == pytest.approx(0.20)
    assert by_code["sz.000002"] == pytest.approx(0.20)

    # 3. 1 IPO missing vol20 fails closed to 0.0 without crashing valid stocks
    dates_30 = pd.bdate_range("2026-03-20", periods=30)
    px_rows = [
        {"stock_code": code, "trade_date": d, "close": 10.0 + idx * 0.1}
        for idx, code in enumerate(("sz.000001", "sz.000002", "sz.000099"), start=1)
        for d in (dates_30[-10:] if code == "sz.000099" else dates_30)
    ]
    h_style = attached.copy()
    h_style["trade_date"] = dates_30[-1]
    h_style["signal_date"] = dates_30[-1]
    h_style["industry"] = ["Tech", "Bank", "Med"]
    vol_limit = StyleBucketLimit("high_vol", "vol20", "gte", 0.40, 0.30)
    styled = attach_pit_style_metrics(h_style, _CompactProvider({"stock_daily": pd.DataFrame(px_rows)}), [vol_limit])
    assert styled.loc[styled["stock_code"] == "sz.000099", "style_data_issue"].iloc[0] != ""
    proj_s, _ = project_account_intents(
        styled, {"S1": 0.5}, max_total_weight=1.0, max_single_name_weight=0.25, style_bucket_limits=[vol_limit],
    )
    assert proj_s.set_index("stock_code")["feasible_portfolio_weight"]["sz.000099"] == pytest.approx(0.0)
    assert proj_s.set_index("stock_code")["feasible_portfolio_weight"]["sz.000001"] == pytest.approx(0.20)


# --------------------------------------------------------------------------------------
# A05-06: _risk_parity zero-var / pairwise-NaN robustness & _premium extra ts_code guard
# --------------------------------------------------------------------------------------
def test_a05_06_risk_parity_handles_zero_var_and_pairwise_nan_and_premium_ignores_unknown_code() -> None:
    rng = np.random.default_rng(7)
    base_ret = rng.normal(-0.01, 0.02, 60)

    df_zero = pd.DataFrame({"518880.SH": base_ret, "511090.SH": np.zeros(60), "510300.SH": base_ret * 1.2})
    w_zero = _risk_parity(df_zero)
    assert np.isfinite(w_zero).all()
    assert (w_zero >= 0.0).all()
    assert float(w_zero.sum()) == pytest.approx(1.0)

    r1 = np.concatenate([base_ret[:30], np.full(30, np.nan)])
    r2 = np.concatenate([np.full(30, np.nan), base_ret[30:]])
    df_nan = pd.DataFrame({"518880.SH": r1, "511090.SH": r2})
    w_nan = _risk_parity(df_nan)
    assert np.isfinite(w_nan).all()
    assert float(w_nan.sum()) == pytest.approx(1.0)

    dates = pd.bdate_range("2026-01-05", periods=5)
    raw = pd.DataFrame({"518880.SH": [5.0] * 5}, index=dates)
    factor = pd.DataFrame({"518880.SH": [1.0] * 5}, index=dates)
    nav = pd.DataFrame([
        {"ts_code": "999999.SH", "nav_date": dates[0], "ann_date": dates[1], "unit_nav": 1.0, "update_flag": 0},
        {"ts_code": "518880.SH", "nav_date": dates[0], "ann_date": dates[1], "unit_nav": 5.0, "update_flag": 0},
    ])
    prem = _premium(nav, raw, factor)
    assert "518880.SH" in prem.columns and "999999.SH" not in prem.columns


# --------------------------------------------------------------------------------------
# A05-07: etf/defense.py::build_targets must block domestic ETFs with +15% premium
# --------------------------------------------------------------------------------------
def test_a05_07_etf_defense_blocks_domestic_defensive_etf_high_premium() -> None:
    dates = pd.bdate_range("2025-07-01", periods=180)
    cols = list(UNIVERSE.keys())
    raw = pd.DataFrame(1.0, index=dates, columns=cols, dtype=float)
    factor = pd.DataFrame(1.0, index=dates, columns=cols, dtype=float)
    amt = pd.DataFrame(2e8, index=dates, columns=cols, dtype=float)
    rng = np.random.default_rng(123)
    for c in cols:
        g = UNIVERSE[c]
        steps = 1.0 + (rng.normal(0.0015, 0.006, len(dates)) if g in ("gold", "duration", "overseas") else np.full(len(dates), 0.0001))
        raw[c] = np.cumprod(steps) * 5.0

    nav_rows = [
        {"ts_code": c, "nav_date": dates[i], "ann_date": dates[i + 1], "unit_nav": float(raw.at[dates[i], c]) / 1.15, "update_flag": 0}
        for c in ("518880.SH", "511090.SH", "513100.SH")
        for i in range(len(dates) - 1)
    ]
    prem = _premium(pd.DataFrame(nav_rows), raw, factor)
    mkt = Market(opens=raw.copy(), closes=raw.copy(), amount=amt, premium=prem, benchmarks=pd.DataFrame(1.0, index=dates, columns=["000300.SH"]))
    targets, _ = build_targets(mkt, "etf_defense_risk_parity", "monthly", dates[130], dates[-1])
    last_t = targets[targets["signal_date"] == targets["signal_date"].max()]
    held = set(last_t["security_code"])
    assert "513100.SH" not in held
    assert "518880.SH" not in held
    assert "511090.SH" not in held
    assert float(last_t["target_weight"].sum()) == pytest.approx(1.0)


# --------------------------------------------------------------------------------------
# A05-08: panic_sniper NaN premium fail-closed & no same-day re-entry on slot expiry
# --------------------------------------------------------------------------------------
def test_a05_08_panic_sniper_nan_premium_fail_closed_and_expiry_cooldown() -> None:
    dates = pd.bdate_range("2026-02-02", periods=70)
    etf_codes = list(PANIC_SNIPER_UNIVERSE.keys()) + ["511880.SH"]
    closes = pd.DataFrame(10.0, index=dates, columns=etf_codes, dtype=float)
    vols = pd.DataFrame(1e7, index=dates, columns=etf_codes, dtype=float)
    amts = pd.DataFrame(2e8, index=dates, columns=etf_codes, dtype=float)
    prem = pd.DataFrame(0.005, index=dates, columns=etf_codes, dtype=float)
    rets = [0.001] * 60 + [-0.05, -0.05, -0.05, -0.05, -0.02, -0.05, -0.05, -0.02, -0.01, 0.0]
    for c in etf_codes:
        if c in ("511880.SH", "511010.SH"):
            continue
        p = 10.0
        vals = []
        for i, r in enumerate(rets):
            extra = -0.01 if (i >= 60 and c in ("510300.SH", "510500.SH")) else 0.0
            p *= (1.0 + r + extra)
            vals.append(p)
        closes[c] = vals
    prem["510300.SH"] = 0.12
    prem["510500.SH"] = np.nan

    targets, _ = build_etf_panic_sniper_targets(closes, vols, amts, premium=prem, include_live_tail=True)
    t_crash = targets[targets["signal_date"] == dates[61]]
    crash_codes = set(t_crash.loc[t_crash["role"] == "offensive_panic_sniper", "security_code"])
    assert "510300.SH" not in crash_codes
    assert "510500.SH" not in crash_codes  # NaN premium must fail closed!

    # On Day+5 expiry (dates[66]), expired slots must not re-enter on the exact same session
    t_exp = targets[targets["signal_date"] == dates[66]]
    exp_codes = set(t_exp.loc[t_exp["role"] == "offensive_panic_sniper", "security_code"])
    assert crash_codes.isdisjoint(exp_codes)


# --------------------------------------------------------------------------------------
# A05-09: allocation_ledger fail-closed on missing strategy & reject negative/sum>1
# --------------------------------------------------------------------------------------
def test_a05_09_allocation_ledger_fail_closed_and_rejects_invalid_multipliers() -> None:
    base = {
        "S1": AllocationDecision("S1", 0.25, 0.25, "ALLOCATED", True, "ACTIVE"),
        "S2": AllocationDecision("S2", 0.25, 0.25, "ALLOCATED", True, "ACTIVE"),
    }
    act_missing = pd.DataFrame([
        {"trade_date": "2026-04-10", "strategy_id": "S1", "weight_multiplier": 0.5, "reason_codes": "ok"},
        # S2 missing -> must fail closed to 0.0, not 1.0!
    ])
    led = allocation_ledger(base, act_missing, trade_date="2026-04-10", apply_activation=True)
    s2 = led.loc[led["strategy_id"] == "S2"].iloc[0]
    assert float(s2["activation_multiplier"]) == pytest.approx(0.0)
    assert float(s2["effective_weight"]) == pytest.approx(0.0)

    act_neg = pd.DataFrame([
        {"trade_date": "2026-04-10", "strategy_id": "S1", "weight_multiplier": -0.5},
    ])
    with pytest.raises(ValueError, match="weight_multiplier"):
        allocation_ledger(base, act_neg, trade_date="2026-04-10", apply_activation=True)

    base_nocap = {"S4": AllocationDecision("S4", 0.25, None, "ALLOCATED", True, "ACTIVE")}
    act_over = pd.DataFrame([
        {"trade_date": "2026-04-10", "strategy_id": "S4", "weight_multiplier": 5.0},
    ])
    with pytest.raises(ValueError, match="exceeds one"):
        allocation_ledger(base_nocap, act_over, trade_date="2026-04-10", apply_activation=True)
