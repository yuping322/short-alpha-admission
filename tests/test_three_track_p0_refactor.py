"""Comprehensive unit tests for the Three-Track Short-Cycle P0 Refactor (Tracks B, C, A)."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from short_alpha_admission.etf.book_comparison import replay_dynamic_cash_sweep
from short_alpha_admission.etf.defense import Market
from short_alpha_admission.etf.panic_sniper import (
    build_etf_panic_sniper_targets,
    compute_etf_panic_indicators,
)
from short_alpha_admission.etf.sources import PANIC_SNIPER_UNIVERSE
from short_alpha_admission.execution.accounting import daily_pnl
from short_alpha_admission.execution.simulator import ExecutionConfig, apply_execution
from short_alpha_admission.paper.rebalance import plan_netted_delta_orders
from short_alpha_admission.plugins.configs import run_config
from short_alpha_admission.plugins.registry import build_registry, resolve_registry
from short_alpha_admission_extensions.intraday.auction_replay import (
    AuctionReplayConfig,
    build_prescreen_pools,
    run_auction_replay,
)
from short_alpha_admission_extensions.strategies.industry_signals import industry_attack_share
from short_alpha_admission_extensions.strategies.micro_cap_guards import (
    acute_selloff_breaker,
    calendar_cash_guard,
    combine_micro_cap_guards,
    csi1000_diffusion_scaler,
    is_post_cash_reentry_day,
)
from short_alpha_admission_extensions.strategies.small_cap_funnel import (
    apply_rank_buffer,
    apply_small_cap_funnel,
)
from short_alpha_admission_extensions.strategies.sniper_panic_pcr_breadth import (
    build_sniper_panic_pcr_breadth,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class _FakeProvider:
    def __init__(self, tables: dict[str, pd.DataFrame]):
        self._tables = tables

    def read(self, dataset_id: str, request=None) -> pd.DataFrame:
        df = self._tables.get(dataset_id)
        if df is None:
            return pd.DataFrame()
        return df.copy()

    def known_at(self, deps, dates):
        return pd.Series([f"{pd.Timestamp(d).date().isoformat()}T18:00:00+08:00" for d in dates])


# ─────────────────────────── Track B Tests ───────────────────────────


def test_etf_panic_sniper_bias_cgo_breadth_and_cash_park() -> None:
    assert len(PANIC_SNIPER_UNIVERSE) == 20
    dates = pd.bdate_range("2025-01-02", periods=80)
    off_codes = ["510300.SH", "510500.SH", "512100.SH", "159915.SZ", "512480.SH"]
    all_codes = [*off_codes, "511880.SH"]

    closes = pd.DataFrame(1.0, index=dates, columns=all_codes)
    volumes = pd.DataFrame(1_000_000.0, index=dates, columns=all_codes)
    amount = pd.DataFrame(100_000_000.0, index=dates, columns=all_codes)

    # Create a broad panic flush on day 65 across 2/5 = 40% offensive ETFs (>= 20% breadth)
    closes.loc[dates[65], ["510300.SH", "512480.SH"]] = 0.90  # BIAS_6 ~ -8.5% <= -5%
    volumes.loc[dates[65], ["510300.SH", "512480.SH"]] = 800_000.0

    ind = compute_etf_panic_indicators(closes, volumes, offensive_codes=off_codes)
    # Zero .bfill() leakage: early warmup rows for CGO_60 must be NaN
    assert ind.cgo_60.iloc[:30].isna().all().all()
    assert ind.panic_breadth.loc[dates[65]] == pytest.approx(0.40)

    targets, diag = build_etf_panic_sniper_targets(
        closes, volumes, amount,
        start=dates[60], end=dates[75],
        max_slots=4, slot_weight=0.25, hold_days=5,
        offensive_codes=off_codes,
    )
    assert not targets.empty
    # On signal_date=dates[65], both panic ETFs enter and idle weight parks in 511880.SH
    day65 = targets.loc[targets["signal_date"] == dates[65]]
    assert set(day65.loc[day65["role"] == "offensive_panic_sniper", "security_code"]) == {"510300.SH", "512480.SH"}
    assert (day65.loc[day65["role"] == "cash_park", "security_code"] == "511880.SH").all()
    assert day65["target_weight"].sum() == pytest.approx(1.0)
    assert (day65.loc[day65["role"] == "offensive_panic_sniper", "target_weight"] <= 0.25 + 1e-9).all()

    # After 5 holding sessions (by signal_date=dates[70]), slots expire back to 100% cash park
    day70 = targets.loc[targets["signal_date"] == dates[70]]
    assert (day70["role"] == "cash_park").all()
    assert day70["target_weight"].sum() == pytest.approx(1.0)


def test_replay_dynamic_cash_sweep() -> None:
    dates = pd.bdate_range("2025-06-02", periods=6)
    closes = pd.DataFrame({"511880.SH": [100.0, 100.01, 100.02, 100.03, 100.04, 100.05]}, index=dates)
    market = Market(
        opens=closes, closes=closes,
        amount=pd.DataFrame({"511880.SH": [1e9] * 6}, index=dates),
        premium=pd.DataFrame(0.0, index=dates, columns=["511880.SH"]),
        benchmarks=pd.DataFrame(index=dates),
    )
    ledger = pd.DataFrame({
        "opening_equity_cny": [1_000_000.0] * 6,
        "equity_cny": [1_000_000.0] * 6,
        "cash_cny": [800_000.0, 800_000.0, 200_000.0, 200_000.0, 900_000.0, 900_000.0],
        "buy_notional_cny": [0.0] * 6,
        "fees_cny": [0.0] * 6,
        "net_return": [0.0] * 6,
    }, index=dates)
    res = replay_dynamic_cash_sweep(ledger, market, dates, one_way_cost_bps=0.0)
    assert len(res) == 6
    assert res["sweep_code"].eq("511880.SH").all()
    assert res["cum_incremental_pnl_cny"].iloc[-1] > 0.0
    assert res["combined_equity_cny"].iloc[-1] > 1_000_000.0


def test_sniper_panic_pcr_fallback_and_vol_scale() -> None:
    dates = pd.bdate_range("2025-01-02", periods=90)
    rows_p, rows_b, rows_f = [], [], []
    for idx, d in enumerate(dates):
        for s_i in range(6):
            code = f"sz.00000{s_i + 1}"
            base_px = 10.0 + 0.01 * idx
            px = base_px * (1.0 - (0.03 + 0.005 * s_i) * (idx - 79)) if 80 <= idx <= 85 else base_px
            rows_p.append({
                "stock_code": code, "trade_date": d, "close": px,
                "amount_cny": 100_000_000.0, "volume": 10_000_000.0, "down_limit": px * 0.85,
            })
            rows_b.append({"stock_code": code, "trade_date": d, "pe_ttm": 15.0 + s_i, "circ_mv_cny": 5e9})
        if idx == 0:
            for s_i in range(6):
                rows_f.append({
                    "stock_code": f"sz.00000{s_i + 1}",
                    "pub_date": pd.Timestamp("2024-11-01"),
                    "stat_date": pd.Timestamp("2024-09-30"),
                    "roe": 12.0 + s_i,
                })

    # Severe CSI1000 drop on day 85 (ret5 = -7% <= -4%) triggers breadth_only even with NO option_pcr!
    bench_csi1000 = pd.DataFrame({
        "trade_date": dates,
        "close": [6000.0 * (0.93 if idx == 85 else 1.0) for idx in range(len(dates))],
    })
    # High-volatility HS300 (alternating +/-3% -> annualized vol ~47% -> scale ~0.18/0.47 ~ 0.38 < 1.0)
    hs300_vals = [4000.0 * (1.03 if idx % 2 == 0 else 0.97) for idx in range(len(dates))]
    bench_hs300 = pd.DataFrame({"trade_date": dates, "close": hs300_vals})

    prov = _FakeProvider({
        "stock_daily": pd.DataFrame(rows_p),
        "daily_basic": pd.DataFrame(rows_b),
        "fina_indicator": pd.DataFrame(rows_f),
        "benchmark_csi1000": bench_csi1000,
        "benchmark_hs300": bench_hs300,
        # Intentionally omit option_pcr to test fallback!
    })
    signals, daily = build_sniper_panic_pcr_breadth(
        PROJECT_ROOT, start=str(dates[80].date()), end=str(dates[-1].date()),
        top_n=40, hold_days=5, allow_pcr_fallback=True, use_hs300_vol_scale=True,
        data_provider=prov,
    )
    assert not signals.empty
    assert signals["defect_tags"].str.contains("pcr_fallback_breadth_only").all()
    assert bool(daily["pcr_fallback"].iloc[0]) is True
    # Vol scale must strictly reduce weights below 1/40 = 0.025 (and >= 0.20/40 = 0.005)
    assert 0.005 <= float(signals["target_weight"].max()) < 0.020


# ─────────────────────────── Track C Tests ───────────────────────────


def test_small_cap_funnel_and_rank_buffer() -> None:
    dates = pd.bdate_range("2025-01-02", periods=30)
    # 5 stocks: 1 valid, 1 STAR, 1 ST, 1 loss-making, 1 low-revenue (<200M)
    stocks = ["sz.000001", "sh.688001", "sz.000002", "sz.000003", "sz.000004"]
    rows_p, rows_b, rows_st = [], [], []
    for d in dates:
        for sc in stocks:
            rows_p.append({
                "stock_code": sc, "trade_date": d, "close": 12.0,
                "amount_cny": 50_000_000.0, "volume_shares": 4_000_000.0,
                "up_limit": 13.5, "down_limit": 10.5,
            })
            rows_b.append({
                "stock_code": sc, "trade_date": d,
                "circ_mv_cny": 3e9,
                "total_mv_cny": 1.0e8 if sc == "sz.000004" else 3.0e9,  # implied rev=1e8/1=1e8 < 2e8
                "pe_ttm": -5.0 if sc == "sz.000003" else 20.0,
                "ps_ttm": 1.0,
            })
            rows_st.append({
                "stock_code": sc, "trade_date": d,
                "is_st_pit": sc == "sz.000002",
            })

    stock_basic = pd.DataFrame({
        "stock_code": stocks,
        "list_date": ["20200101"] * len(stocks),
        "delist_date": [None] * len(stocks),
    })
    fina = pd.DataFrame({
        "stock_code": stocks,
        "pub_date": [pd.Timestamp("2024-11-01")] * len(stocks),
        "stat_date": [pd.Timestamp("2024-09-30")] * len(stocks),
        "roe_waa": [10.0] * len(stocks),
        "ocf_to_profit": [1.2] * len(stocks),
    })
    prov = _FakeProvider({
        "stock_basic": stock_basic,
        "st_flags_pit": pd.DataFrame(rows_st),
        "daily_basic": pd.DataFrame(rows_b),
        "fina_indicator": fina,
    })
    filtered = apply_small_cap_funnel(
        pd.DataFrame(rows_p), data_provider=prov, start="2025-01-02", end="2025-03-01",
    )
    assert set(filtered["stock_code"].unique()) == {"sz.000001"}

    # Verify rank buffer hysteresis (buy_n=2, hold_n=4)
    scores = pd.DataFrame([
        # Day 1: top 2 are A, B
        {"trade_date": pd.Timestamp("2025-02-03"), "stock_code": "A", "score": 10.0},
        {"trade_date": pd.Timestamp("2025-02-03"), "stock_code": "B", "score": 9.0},
        {"trade_date": pd.Timestamp("2025-02-03"), "stock_code": "C", "score": 8.0},
        {"trade_date": pd.Timestamp("2025-02-03"), "stock_code": "D", "score": 7.0},
        {"trade_date": pd.Timestamp("2025-02-03"), "stock_code": "E", "score": 6.0},
        # Day 2: A drops to rank 3 (<= hold_n=4 -> KEPT!), B drops to rank 5 (> hold_n=4 -> SOLD, replaced by C)
        {"trade_date": pd.Timestamp("2025-02-10"), "stock_code": "C", "score": 10.0},
        {"trade_date": pd.Timestamp("2025-02-10"), "stock_code": "D", "score": 9.0},
        {"trade_date": pd.Timestamp("2025-02-10"), "stock_code": "A", "score": 8.0},
        {"trade_date": pd.Timestamp("2025-02-10"), "stock_code": "E", "score": 7.0},
        {"trade_date": pd.Timestamp("2025-02-10"), "stock_code": "B", "score": 6.0},
    ])
    picked = apply_rank_buffer(scores, buy_n=2, hold_n=4)
    day2 = set(picked.loc[picked["trade_date"] == pd.Timestamp("2025-02-10"), "stock_code"])
    assert day2 == {"A", "C"}


def test_micro_cap_guards_calendar_breaker_diffusion() -> None:
    # 1. Calendar cash guard & Feb/May first-day re-entry
    dates = pd.DatetimeIndex([
        "2025-01-27", "2025-02-05", "2025-02-06", "2025-04-30", "2025-05-06", "2025-05-07",
    ])
    cash = calendar_cash_guard(dates)
    reentry = is_post_cash_reentry_day(dates)
    assert bool(cash.loc[pd.Timestamp("2025-01-27")]) is True
    assert bool(cash.loc[pd.Timestamp("2025-04-30")]) is True
    assert bool(reentry.loc[pd.Timestamp("2025-02-05")]) is True
    assert bool(reentry.loc[pd.Timestamp("2025-05-06")]) is True
    assert bool(reentry.loc[pd.Timestamp("2025-02-06")]) is False

    # 2. Acute selloff breaker (#28) + Diffusion scaler (#37)
    bdates = pd.bdate_range("2025-02-05", periods=45)
    rows = []
    for idx, d in enumerate(bdates):
        for i in range(25):
            # Steadily falling prices after day 20, with sharp -5% crash on day 30
            if idx < 20:
                px = 10.0 + 0.05 * idx
            elif idx == 30:
                px = 10.0 * 0.90  # sharp -10% drop on day 30
            else:
                px = 10.0 - 0.05 * (idx - 20)
            rows.append({
                "stock_code": f"sz.000{i:03d}", "trade_date": d,
                "close": px, "circ_mv_cny": 1e9 + i * 1e8,
            })
    panel = pd.DataFrame(rows)
    brk = acute_selloff_breaker(panel, bottom_n=20, cooldown_days=5)
    assert bool(brk.loc[bdates[30], "trigger"]) is True
    assert brk.loc[bdates[30]:bdates[34], "is_halted"].all()
    assert bool(brk.loc[bdates[35], "is_halted"]) is False

    diff = csi1000_diffusion_scaler(panel)
    assert float(diff["diffusion_scale"].iloc[-1]) == pytest.approx(0.5)

    combined = combine_micro_cap_guards(panel, use_calendar_cash=False)
    assert float(combined.loc[bdates[30], "exposure_scale"]) == pytest.approx(0.0)


def test_rebalance_weight_deadband_and_unsellable_lock() -> None:
    px = {"sz.000001": 10.0, "sz.000002": 10.0, "sz.000003": 10.0, "sz.000004": 10.0}

    # 1. Deadband suppresses tiny adjustment (tw>0 & cw>0) without blocking full liquidation (tw==0)
    plan_db = plan_netted_delta_orders(
        pd.DataFrame([
            {"stock_code": "sz.000001", "target_weight": 0.205},
            {"stock_code": "sz.000002", "target_weight": 0.0},
        ]),
        pd.DataFrame([
            {"stock_code": "sz.000001", "portfolio_weight": 0.20},
            {"stock_code": "sz.000002", "portfolio_weight": 0.005},
        ]),
        capital_base_cny=1_000_000.0,
        reference_prices=px,
        weight_deadband=0.01,
    ).set_index("stock_code")
    assert plan_db.loc["sz.000001", "action"] == "HOLD"
    assert plan_db.loc["sz.000001", "reason"] == "WITHIN_DEADBAND"
    assert plan_db.loc["sz.000002", "action"] == "SELL"

    # 2. Unsellable lock keeps position at cw and rescales remaining targets within original budget
    plan_lock = plan_netted_delta_orders(
        pd.DataFrame([
            {"stock_code": "sz.000003", "target_weight": 0.0},
            {"stock_code": "sz.000004", "target_weight": 0.80},
        ]),
        pd.DataFrame([
            {"stock_code": "sz.000003", "portfolio_weight": 0.30},
        ]),
        capital_base_cny=1_000_000.0,
        reference_prices=px,
        unsellable_codes={"sz.000003"},
    ).set_index("stock_code")
    assert plan_lock.loc["sz.000003", "action"] == "HOLD"
    assert plan_lock.loc["sz.000003", "reason"] == "UNSELLABLE_LOCKED"
    assert float(plan_lock.loc["sz.000004", "target_weight"]) == pytest.approx(0.50)
    assert float(plan_lock["target_weight"].sum()) == pytest.approx(0.80)


# ─────────────────────────── Track A Tests ───────────────────────────


def test_industry_attack_share_and_ma5_stop() -> None:
    # 1. industry_attack_share
    panel = pd.DataFrame([
        {"stock_code": "sz.000001", "trade_date": pd.Timestamp("2025-03-03"), "industry_l2": "电子", "pre_close": 10.0, "high": 11.0, "close": 10.5},
        {"stock_code": "sz.000002", "trade_date": pd.Timestamp("2025-03-03"), "industry_l2": "电子", "pre_close": 10.0, "high": 10.3, "close": 10.1},
        {"stock_code": "sz.000003", "trade_date": pd.Timestamp("2025-03-03"), "industry_l2": "银行", "pre_close": 10.0, "high": 10.2, "close": 10.0},
    ])
    att = industry_attack_share(panel, threshold=0.09, mode="high").set_index("industry_l2")
    assert float(att.loc["电子", "ind_attack_share"]) == pytest.approx(0.5)
    assert float(att.loc["银行", "ind_attack_share"]) == pytest.approx(0.0)

    # 2. MA5 stop in execution/simulator + execution/accounting (T+1 onward, skips limit-down)
    dates = pd.bdate_range("2025-03-03", periods=12)
    closes = [10.0, 10.0, 10.0, 10.0, 10.0, 10.5, 10.6, 9.5, 9.4, 9.6, 9.7, 9.8]
    prices = pd.DataFrame({
        "stock_code": ["sz.000001"] * 12,
        "trade_date": dates,
        "open": closes, "high": closes, "low": closes, "close": closes, "vwap": closes,
        "amount_cny": [100_000_000.0] * 12,
        "volume": [10_000_000.0] * 12,
        "up_limit": [c * 1.10 for c in closes],
        "down_limit": [c * 0.90 for c in closes],
        "is_st_static": [False] * 12,
    })
    # Make day 8 (exit bar after day 7 MA5 breach) limit-down locked so exit delays to day 9!
    prices.loc[8, "down_limit"] = prices.loc[8, "close"]
    sig = pd.DataFrame([{
        "strategy_id": "industry_heat_v3r1", "strategy_version": "v3r1",
        "signal_date": dates[5], "stock_code": "sz.000001", "target_weight": 0.10,
        "hold_days": 5, "role": "window", "entry_model": "next_vwap",
        "source_quality": "test", "signal_source": "test",
    }])
    cfg = ExecutionConfig(ma_stop_window=5, apply_slippage=False, one_way_cost=0.0)
    execs = apply_execution(sig, prices, cfg)
    assert int(execs["ma_stop_window"].iloc[0]) == 5
    _, hold = daily_pnl(execs, prices)
    # Entry on dates[6] (bar 0), MA5 breach on dates[7] (bar 1, close 9.5 < MA5 ~ 10.12),
    # dates[8] is limit-down locked so exit delays to dates[9]!
    assert hold["exit_status"].iloc[0] == "ma5_stop_delayed"
    assert pd.Timestamp(hold["trade_date"].max()) == dates[9]


def test_intraday_auction_replay_t1_and_checkpoints() -> None:
    dates = pd.bdate_range("2025-04-01", periods=5)
    # Day 0: normal; Day 1: first board limit-up; Day 2: 09:25 low-open entry (+0% within [-4%,+2%], auc_vol_ratio=5%)
    # Day 3: 11:25 profit-take (+7% >= +5%)
    daily_bars = pd.DataFrame([
        {"stock_code": "sz.000001", "trade_date": dates[0], "open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0, "volume": 1_000_000, "up_limit": 11.0, "down_limit": 9.0},
        {"stock_code": "sz.000001", "trade_date": dates[1], "open": 10.1, "high": 11.0, "low": 10.0, "close": 11.0, "volume": 2_000_000, "up_limit": 11.0, "down_limit": 9.0},
        {"stock_code": "sz.000001", "trade_date": dates[2], "open": 10.9, "high": 11.5, "low": 10.8, "close": 11.3, "volume": 2_500_000, "up_limit": 12.1, "down_limit": 9.9},
        {"stock_code": "sz.000001", "trade_date": dates[3], "open": 11.4, "high": 12.0, "low": 11.2, "close": 11.8, "volume": 2_000_000, "up_limit": 12.43, "down_limit": 10.17},
        {"stock_code": "sz.000001", "trade_date": dates[4], "open": 11.8, "high": 11.9, "low": 11.6, "close": 11.7, "volume": 1_500_000, "up_limit": 12.98, "down_limit": 10.62},
    ])
    pools = build_prescreen_pools(daily_bars)
    assert bool(pools.loc[pools["signal_date"] == dates[1], "first_board_low_open"].iloc[0]) is True

    auction_quotes = pd.DataFrame([
        {"trade_date": dates[2], "stock_code": "sz.000001", "open_price": 10.9, "auction_volume": 100_000},
    ])
    checkpoints = pd.DataFrame([
        {"trade_date": dates[3], "stock_code": "sz.000001", "px_0930": 11.4, "px_1125": 11.9, "px_1450": 11.8},
    ])
    res = run_auction_replay(
        daily_bars, auction_quotes, checkpoints,
        config=AuctionReplayConfig(initial_cash_cny=100_000.0, slippage_bps=0.0),
    )
    assert res.summary["n_trades"] == 1
    trade = res.trades.iloc[0]
    assert pd.Timestamp(trade["entry_date"]) == dates[2]
    assert pd.Timestamp(trade["exit_date"]) == dates[3]  # Strict T+1
    assert trade["exit_checkpoint"] == "11:25"
    assert trade["exit_reason"] == "profit_take_1125"
    assert trade["net_pnl_cny"] > 0.0


def test_registry_new_strategies_and_frozen_metadata() -> None:
    reg = build_registry(PROJECT_ROOT)
    for sid in ("micro_cap_core_v3", "small_cap_pv_gdhs_v2", "industry_heat_v3r1"):
        assert sid in reg
    resolved = resolve_registry(PROJECT_ROOT, ["micro_cap_core_v3", "small_cap_pv_gdhs_v2", "industry_heat_v3r1"])
    assert len(resolved) == 3

    cfg = run_config("unified_portfolio_v1", project_root=PROJECT_ROOT)
    by_id = {row.strategy_id: row for row in cfg.allocations}
    assert by_id["micro_cap_core_v3"].enabled is True
    assert by_id["small_cap_pv_gdhs_v2"].enabled is True
    assert by_id["industry_heat_v3r1"].enabled is True
    assert by_id["small_cap_fusion"].enabled is False
    assert by_id["small_cap_fusion"].disabled_reason == "superseded"
    assert by_id["small_cap_fusion"].superseded_by == "small_cap_pv_gdhs_v2"
    assert by_id["lhb_union"].enabled is False


def test_b01_b02_ma5_stop_fires_early_on_d3_and_handles_split_adjustment() -> None:
    """Regression for B-01 (D3 early exit on day 1) & B-02 (adjusted close prevents ex-div false stop)."""
    from short_alpha_admission.execution.accounting import daily_pnl
    from short_alpha_admission.execution.simulator import ExecutionConfig, apply_execution

    dates = pd.bdate_range("2025-01-02", periods=10)
    # Stock A: plunges below MA5 on entry day (day 0 = idx 5) -> MUST exit on day 1 (idx 6), NOT scheduled day 2 (idx 7)!
    closes_a = [10.0, 10.0, 10.0, 10.0, 10.0, 8.5, 8.6, 8.7, 8.8, 8.9]
    # Stock B: flat economic value, 2-for-1 split on idx 5 (raw close halves, adj_factor doubles) -> MUST NOT trigger MA5 stop!
    closes_b = [10.0, 10.0, 10.0, 10.0, 10.0, 5.0, 5.0, 5.0, 5.0, 5.0]
    adj_b = [1.0, 1.0, 1.0, 1.0, 1.0, 2.0, 2.0, 2.0, 2.0, 2.0]

    rows = []
    for i, d in enumerate(dates):
        for code, c, adj in (("sz.000001", closes_a[i], 1.0), ("sz.000002", closes_b[i], adj_b[i])):
            rows.append({
                "stock_code": code,
                "trade_date": d,
                "open": c,
                "high": c * 1.01,
                "low": c * 0.99,
                "close": c,
                "vwap": c,
                "volume": 1e6,
                "volume_shares": 1e6,
                "amount_cny": 1e8,
                "adj_factor": adj,
                "up_limit": c * 1.2,
                "down_limit": c * 0.8,
            })
    prices = pd.DataFrame(rows)
    sigs = pd.DataFrame([
        {
            "strategy_id": "test_ma5", "strategy_version": "v1", "signal_date": dates[4],
            "stock_code": "sz.000001", "side": "long", "target_weight": 0.5, "hold_days": 3,
            "entry_model": "next_vwap", "score": 1.0, "rank_pct": 1.0,
        },
        {
            "strategy_id": "test_ma5", "strategy_version": "v1", "signal_date": dates[4],
            "stock_code": "sz.000002", "side": "long", "target_weight": 0.5, "hold_days": 3,
            "entry_model": "next_vwap", "score": 1.0, "rank_pct": 1.0,
        },
    ])
    cfg = ExecutionConfig(one_way_cost=0.0, apply_slippage=False, ma_stop_window=5)
    execs = apply_execution(sigs, prices, cfg, calendar=dates)
    _, trades = daily_pnl(execs, prices, cost=0.0, calendar=dates)
    by_code = trades.groupby("stock_code").agg(exit_status=("exit_status", "first"), max_day=("day_index", "max"))
    assert by_code.loc["sz.000001", "exit_status"] == "ma5_stop"
    assert int(by_code.loc["sz.000001", "max_day"]) == 1  # Exited on T+1 (day_index=1), earlier than scheduled day 2!
    assert by_code.loc["sz.000002", "exit_status"] == "scheduled"  # Split-adjusted close did NOT false-trigger!


def test_b03_auction_replay_no_intraday_cash_time_travel() -> None:
    """Regression for B-03: 09:25 entry cannot spend cash freed by same-day 11:25/14:50 exits."""
    from short_alpha_admission_extensions.intraday.auction_replay import (
        AuctionReplayConfig,
        run_auction_replay,
    )

    dates = pd.bdate_range("2025-03-03", periods=4)
    # Day 0: stock A hits first board; Day 1: buy A at 09:25 (consumes 100% of max_positions=1).
    # Day 1: stock B hits first board; Day 2: A exits at 14:50, B opens at 09:25 -> B MUST NOT be bought on Day 2!
    bars = pd.DataFrame([
        {"stock_code": "sz.000001", "trade_date": dates[0], "open": 10.0, "high": 11.0, "low": 10.0, "close": 11.0, "volume": 1000, "up_limit": 11.0, "down_limit": 9.0},
        {"stock_code": "sz.000001", "trade_date": dates[1], "open": 10.9, "high": 11.2, "low": 10.8, "close": 11.0, "volume": 1000, "up_limit": 12.1, "down_limit": 9.9},
        {"stock_code": "sz.000001", "trade_date": dates[2], "open": 11.0, "high": 11.1, "low": 10.9, "close": 11.0, "volume": 1000, "up_limit": 12.1, "down_limit": 9.9},
        {"stock_code": "sz.000001", "trade_date": dates[3], "open": 11.0, "high": 11.0, "low": 11.0, "close": 11.0, "volume": 1000, "up_limit": 12.1, "down_limit": 9.9},
        {"stock_code": "sz.000002", "trade_date": dates[0], "open": 10.0, "high": 10.2, "low": 9.9, "close": 10.0, "volume": 1000, "up_limit": 11.0, "down_limit": 9.0},
        {"stock_code": "sz.000002", "trade_date": dates[1], "open": 10.0, "high": 11.0, "low": 10.0, "close": 11.0, "volume": 1000, "up_limit": 11.0, "down_limit": 9.0},
        {"stock_code": "sz.000002", "trade_date": dates[2], "open": 10.9, "high": 11.2, "low": 10.8, "close": 11.0, "volume": 1000, "up_limit": 12.1, "down_limit": 9.9},
        {"stock_code": "sz.000002", "trade_date": dates[3], "open": 11.0, "high": 11.0, "low": 11.0, "close": 11.0, "volume": 1000, "up_limit": 12.1, "down_limit": 9.9},
    ])
    auc = pd.DataFrame([
        {"trade_date": dates[1], "stock_code": "sz.000001", "open_price": 10.9, "auction_volume": 100},
        {"trade_date": dates[2], "stock_code": "sz.000002", "open_price": 10.9, "auction_volume": 100},
    ])
    chk = pd.DataFrame([
        {"trade_date": dates[2], "stock_code": "sz.000001", "px_0930": 11.0, "px_1125": 11.0, "px_1450": 11.0},
    ])
    cfg = AuctionReplayConfig(max_positions=1, max_position_weight=0.95)
    res = run_auction_replay(bars, auc, chk, config=cfg)
    assert list(res.trades["stock_code"]) == ["sz.000001"]  # sz.000002 was NOT bought with future 14:50 slot/cash!


def test_b07_rank_buffer_resets_after_cash_gap() -> None:
    """Regression for B-07: apply_rank_buffer clears stale incumbents on reset_dates."""
    from short_alpha_admission_extensions.strategies.small_cap_funnel import apply_rank_buffer

    d1, d2 = pd.Timestamp("2024-12-30"), pd.Timestamp("2025-02-05")
    df = pd.DataFrame([
        {"trade_date": d1, "stock_code": "A", "score": 10.0},
        {"trade_date": d1, "stock_code": "B", "score": 9.0},
        {"trade_date": d1, "stock_code": "C", "score": 8.0},
        {"trade_date": d2, "stock_code": "C", "score": 10.0},
        {"trade_date": d2, "stock_code": "B", "score": 9.0},
        {"trade_date": d2, "stock_code": "A", "score": 8.0},
    ])
    # Without reset: A is rank 3 <= hold_n=3, so A stays as incumbent for buy_n=2
    no_reset = apply_rank_buffer(df, buy_n=2, hold_n=3)
    assert set(no_reset.loc[no_reset["trade_date"] == d2, "stock_code"]) == {"A", "B"}
    # With reset on d2 (post-cash): held is cleared -> pure top-2 = {C, B}
    with_reset = apply_rank_buffer(df, buy_n=2, hold_n=3, reset_dates={d2})
    assert set(with_reset.loc[with_reset["trade_date"] == d2, "stock_code"]) == {"C", "B"}


def test_b09_etf_panic_sniper_include_live_tail() -> None:
    """Regression for B-09: include_live_tail=True emits live target for final session dates[-1]."""
    from short_alpha_admission.etf.panic_sniper import build_etf_panic_sniper_targets

    dates = pd.bdate_range("2025-01-02", periods=65)
    closes = pd.DataFrame({"510300.SH": 4.0, "511880.SH": 100.0}, index=dates)
    amount = pd.DataFrame({"510300.SH": 5e8, "511880.SH": 5e8}, index=dates)
    t_bt, d_bt = build_etf_panic_sniper_targets(closes, None, amount, include_live_tail=False)
    t_live, d_live = build_etf_panic_sniper_targets(closes, None, amount, include_live_tail=True)
    assert pd.Timestamp(d_bt["trade_date"].max()) == dates[-2]
    assert pd.Timestamp(d_live["trade_date"].max()) == dates[-1]
    assert pd.Timestamp(t_live["effective_date"].max()) > dates[-1]
