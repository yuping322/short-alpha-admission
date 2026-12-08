from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.etf.defense import STRATEGIES
from short_alpha_admission_extensions.research.cross_asset import (
    CASH,
    CrossMarket,
    apply_buffer,
    build_discount_basis_sniper,
    build_duration_rotation,
    build_macro_tsmom,
    simulate,
)
from short_alpha_admission_extensions.research.market import build_market_from_frames


def _market(prices: dict[str, np.ndarray], amount: float = 80_000_000) -> CrossMarket:
    index = pd.bdate_range("2021-01-04", periods=len(next(iter(prices.values()))))
    close = pd.DataFrame(prices, index=index)
    premium = pd.DataFrame(0.0, index=index, columns=close.columns)
    return CrossMarket(
        opens=close.copy(),
        closes=close,
        amount=pd.DataFrame(amount, index=index, columns=close.columns),
        premium=premium,
        benchmarks=close.iloc[:, :1].rename(columns={close.columns[0]: "000300.SH"}),
    )


def test_existing_etf_defense_names_stay_unchanged() -> None:
    assert STRATEGIES == ("etf_defense_risk_parity", "etf_defense_momentum")


def test_buffer_keeps_a_small_drift_and_still_sums_to_one() -> None:
    previous = pd.Series({"511010.SH": 0.40, "511880.SH": 0.60})
    proposed = pd.Series({"511010.SH": 0.43, "511090.SH": 0.20})
    mixed = apply_buffer(previous, proposed, 0.05, "511880.SH")
    assert mixed["511010.SH"] == pytest.approx(0.40)
    assert mixed["511090.SH"] == pytest.approx(0.20)
    assert mixed.sum() == pytest.approx(1.0)


def test_duration_rotation_holds_the_uptrend_and_returns_to_reserve() -> None:
    rng = np.random.default_rng(7)
    up = 100 * np.cumprod(1 + 0.001 + rng.normal(0, 0.002, 180))
    down_path = np.r_[0.001 + rng.normal(0, 0.002, 140), -0.02 + rng.normal(0, 0.002, 40)]
    down = 100 * np.cumprod(1 + down_path)
    flat = 100 * np.cumprod(1 + rng.normal(0, 0.0002, 180))
    market = _market({"511090.SH": up, "511010.SH": down, "511360.SH": flat, "511880.SH": flat})
    targets = build_duration_rotation(
        market, "weekly", market.closes.index[40], market.closes.index[-1],
        windows=(5, 10, 20), ma_window=10, vol_window=10, min_history=30, buffer=0.0,
    )
    last_up = targets.loc[targets["signal_date"].between(market.closes.index[80], market.closes.index[110])]
    assert (last_up.loc[last_up["security_code"].eq("511090.SH"), "target_weight"] > 0).any()
    last = targets.groupby("effective_date").last()
    # The falling 10Y sleeve is out; the rising 30Y sleeve is the risk asset.
    broken = targets.loc[targets["signal_date"].ge(market.closes.index[160])]
    assert broken.loc[broken["security_code"].eq("511010.SH"), "target_weight"].sum() == 0
    assert set(broken["security_code"]).issubset({"511090.SH", "511360.SH", "511880.SH", CASH})
    assert last["target_weight"].ge(0).all()


def test_tsmom_keeps_equity_and_overseas_inside_the_caps() -> None:
    rng = np.random.default_rng(11)
    index = np.arange(180)
    noise = rng.normal(0, 0.003, 180)
    prices = {
        "518880.SH": 100 * np.cumprod(1 + 0.001 + noise),
        "159980.SZ": 100 * np.cumprod(1 + np.where(index > 30, 0.002, -0.001) + noise),
        "513100.SH": 100 * np.cumprod(1 + 0.0015 + noise),
        "513500.SH": 100 * np.cumprod(1 + 0.0012 + noise),
        "511010.SH": 100 * np.cumprod(1 + 0.0002 + noise * 0.2),
        "511360.SH": 100 * np.cumprod(1 + noise * 0.05),
    }
    market = _market(prices)
    market.premium.loc[:, "513100.SH"] = 0.05
    targets = build_macro_tsmom(
        market, "monthly", market.closes.index[20], market.closes.index[-1],
        windows=(5, 10, 20), vol_window=10, min_history=25, buffer=0.0,
    )
    assert targets.loc[targets["security_code"].eq("513100.SH"), "target_weight"].sum() == 0
    risky = targets.loc[~targets["security_code"].isin(["511360.SH", CASH])]
    assert set(risky["security_code"]).issubset(set(prices) - {"513100.SH"})
    totals = targets.groupby("effective_date")["target_weight"].sum()
    assert np.allclose(totals, 1.0)


def test_discount_sniper_enters_once_and_does_not_rebalance_every_day() -> None:
    flat = np.full(160, 100.0)
    market = _market({"510500.SH": flat, "511880.SH": flat})
    market.premium["510500.SH"] = 0.0
    market.premium.iloc[130:, market.premium.columns.get_loc("510500.SH")] = -0.02
    basis = pd.DataFrame(0.0, index=market.closes.index, columns=["IC", "IM"])
    targets = build_discount_basis_sniper(
        market, basis, market.closes.index[0], market.closes.index[-1], hold_days=5, lookback=30,
    )
    held = targets.loc[targets["security_code"].eq("510500.SH")]
    assert len(held) == 1
    assert held["target_weight"].iloc[0] == pytest.approx(1.0)


def test_next_open_cost_matches_the_etf_defense_accounting() -> None:
    days = pd.bdate_range("2026-04-06", periods=3)
    opens = pd.DataFrame({"518880.SH": [100.0, 100.0, 81.0], "511010.SH": [100.0, 100.0, 100.0]}, index=days)
    closes = opens.copy()
    closes.loc[days[1], "518880.SH"] = 90.0
    market = CrossMarket(opens, closes, opens * 0 + 1e8, opens * 0, opens.iloc[:, :1])
    targets = pd.DataFrame([
        (days[0], days[1], "518880.SH", 1.0),
        (days[1], days[2], "511010.SH", 1.0),
    ], columns=["signal_date", "effective_date", "security_code", "target_weight"])
    pnl = simulate(market, targets, days[0], days[-1], 10)
    assert pnl["nav"].iloc[1] == pytest.approx(0.90 / 1.001)
    assert pnl["nav"].iloc[2] == pytest.approx(0.81 / 1.001 * 0.999 / 1.001)


def test_buffer_reapplies_the_overseas_cap() -> None:
    previous = pd.Series({"513100.SH": 0.20, "513500.SH": 0.10, "511360.SH": 0.70})
    proposed = pd.Series({"513100.SH": 0.20, "513500.SH": 0.09, "511360.SH": 0.71})
    groups = {"513100.SH": "overseas", "513500.SH": "overseas", "511360.SH": "reserve"}
    mixed = apply_buffer(
        previous, proposed, 0.05, "511360.SH",
        code_caps={"513100.SH": 0.25, "513500.SH": 0.25},
        groups=groups, group_caps={"overseas": 0.25},
    )
    overseas = float(mixed.get("513100.SH", 0.0) + mixed.get("513500.SH", 0.0))
    assert overseas == pytest.approx(0.25)
    assert mixed.sum() == pytest.approx(1.0)


def test_missing_open_falls_back_to_cash_instead_of_other_etfs() -> None:
    days = pd.bdate_range("2026-04-06", periods=2)
    opens = pd.DataFrame({"518880.SH": [np.nan, 100.0], "511010.SH": [100.0, 100.0]}, index=days)
    closes = pd.DataFrame({"518880.SH": [100.0, 100.0], "511010.SH": [100.0, 100.0]}, index=days)
    market = CrossMarket(opens, closes, opens * 0 + 1e8, opens * 0, opens.iloc[:, :1])
    targets = pd.DataFrame(
        [(days[0], days[0], "518880.SH", 0.5), (days[0], days[0], "511010.SH", 0.5)],
        columns=["signal_date", "effective_date", "security_code", "target_weight"],
    )
    pnl = simulate(
        market, targets, days[0], days[-1], 10,
        {"518880.SH": "gold", "511010.SH": "bond"},
    )
    assert pnl["cash_weight"].iloc[0] > 0.4
    assert pnl["weight_bond"].iloc[0] < 0.6
    assert pnl["weight_gold"].iloc[0] == pytest.approx(0.0)


def test_market_uses_raw_close_nav_and_tushare_amount() -> None:
    days = pd.bdate_range("2026-04-06", periods=8)
    code = "513100.SH"
    daily = pd.DataFrame({
        "ts_code": code,
        "trade_date": days,
        "open": 0.50,
        "close": 0.50,
        "amount": 30_000.0,
    })
    adjustment = pd.DataFrame({"ts_code": code, "trade_date": days, "adj_factor": 2.0})
    nav = pd.DataFrame({
        "ts_code": [code],
        "nav_date": [days[0]],
        "ann_date": [days[1]],
        "unit_nav": [0.50],
        "update_flag": ["0"],
    })
    index_daily = pd.DataFrame({"ts_code": "000300.SH", "trade_date": days, "close": 3000.0})
    market, diagnostics = build_market_from_frames(daily, adjustment, nav, days, index_daily)
    assert market.closes[code].iloc[0] == pytest.approx(1.0)
    assert market.amount[code].iloc[0] == pytest.approx(30_000_000.0)
    assert market.premium[code].iloc[2] == pytest.approx(0.0)
    assert "median_abs_premium" in diagnostics[code]
    broken = adjustment.copy()
    broken["adj_factor"] = np.nan
    with pytest.raises(ValueError):
        build_market_from_frames(daily, broken, nav, days, index_daily)


def test_fallback_nav_scale_mismatch_fails_closed() -> None:
    days = pd.bdate_range("2026-04-06", periods=8)
    code = "513100.SH"
    daily = pd.DataFrame({
        "ts_code": code,
        "trade_date": days,
        "open": 1.20,
        "close": 1.20,
        "amount": 30_000.0,
    })
    adjustment = pd.DataFrame({"ts_code": code, "trade_date": days, "adj_factor": 1.0})
    nav = pd.DataFrame({
        "ts_code": [code],
        "nav_date": [days[0]],
        "ann_date": [days[2]],
        "unit_nav": [1.00],
        "update_flag": ["0"],
    })
    index_daily = pd.DataFrame({"ts_code": "000300.SH", "trade_date": days, "close": 3000.0})
    market, diagnostics = build_market_from_frames(
        daily, adjustment, nav, days, index_daily, fallback_nav_codes={code},
    )
    assert market.premium[code].isna().all()
    assert "eastmoney premium scale rejected" in diagnostics[code]
