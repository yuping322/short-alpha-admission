from __future__ import annotations

import numpy as np
import pandas as pd

from short_alpha_admission_extensions.research.event_formulas import (
    analyst_revision_acceleration,
    cancellation_buybacks,
    distress_first_profit,
    double_low,
    holder_count_decline,
    insider_clusters,
    margin_liquidation_rebound,
    slow_bleed_first_yang,
)
from short_alpha_admission_extensions.research.pure_alpha_gate import (
    GateSeries,
    evaluate_gate,
    factor_alpha,
    newey_west_ols,
    profit_concentration,
    residual_dispersion,
    strip_accounting_columns,
    weekly_turnover,
)


def _day_index(n: int = 400) -> pd.DatetimeIndex:
    return pd.bdate_range("2020-01-01", periods=n)


def test_newey_west_recovers_a_noiseless_daily_alpha() -> None:
    index = _day_index(300)
    market = np.linspace(-0.02, 0.02, len(index))
    y = 0.001 + 0.4 * market
    design = np.column_stack([np.ones(len(index)), market])
    fit = newey_west_ols(y, design, lags=5)
    assert fit["alpha_daily"] == pytest_approx(0.001)
    assert fit["r2"] == pytest_approx(1.0)
    assert fit["alpha_t"] > 1.8


def pytest_approx(value: float):
    import pytest
    return pytest.approx(value)


def test_gate3_rejects_near_clone_of_a_live_engine() -> None:
    index = _day_index(120)
    rng = np.random.default_rng(0)
    bench = pd.DataFrame({
        "000300.SH": rng.normal(0, 0.01, len(index)),
        "000905.SH": rng.normal(0, 0.01, len(index)),
        "000852.SH": rng.normal(0, 0.01, len(index)),
    }, index=index)
    engine = pd.Series(rng.normal(0.001, 0.005, len(index)), index=index)
    clone = engine + rng.normal(0, 1e-6, len(index))
    engines = pd.DataFrame({"panic_rebound_v1": engine})
    fit = residual_dispersion(clone, engines, bench)
    assert fit["mean"] == pytest_approx(1.0)
    assert not fit["pass"]


def test_resident_gate_fails_closed_without_engine_or_factor_panels() -> None:
    index = _day_index()
    returns = pd.Series(0.0004, index=index)
    verdict = evaluate_gate(GateSeries(
        strategy_id="example",
        asset_class="etf",
        style="resident",
        accounting="next_open_brentq",
        cost_bps=10,
        stress_cost_bps=20,
        net_return=returns,
        stress_return=returns,
        gross_turnover=pd.Series(0.01, index=index),
    ))
    assert verdict["verdict"] == "FAIL"
    assert verdict["gates"]["pit_cost"]["pass"]
    assert verdict["gates"]["turnover_or_frequency"]["pass"]
    assert not verdict["gates"]["dispersion"]["pass"]
    assert not verdict["gates"]["pure_alpha"]["pass"]


def test_turnover_and_concentration_rules() -> None:
    index = _day_index(40)
    assert weekly_turnover(pd.Series(0.1, index=index)) < 2
    lumpy = pd.Series(0.0, index=pd.bdate_range("2022-01-03", periods=60))
    lumpy.iloc[0] = 1.0
    assert profit_concentration(lumpy) > 0.5


def test_stock_accounting_must_be_the_replay_engine() -> None:
    index = _day_index(30)
    flat = pd.Series(0.0, index=index)
    verdict = evaluate_gate(GateSeries(
        strategy_id="insider",
        asset_class="stock",
        style="sniper",
        accounting="next_open_all_in_bps",
        cost_bps=25,
        stress_cost_bps=25,
        net_return=flat,
        stress_return=flat,
        gross_turnover=flat,
    ))
    assert not verdict["gates"]["pit_cost"]["pass"]


def test_double_low_is_price_plus_conversion_premium() -> None:
    price = pd.Series([110.0])
    value = pd.Series([100.0])
    assert double_low(price, value).iloc[0] == pytest_approx(120.0)


def test_losing_resident_fails_even_when_turnover_is_low() -> None:
    index = _day_index()
    returns = pd.Series(-0.001, index=index)
    verdict = evaluate_gate(GateSeries(
        strategy_id="loser",
        asset_class="etf",
        style="resident",
        accounting="next_open_brentq",
        cost_bps=10,
        stress_cost_bps=20,
        net_return=returns,
        stress_return=returns,
        gross_turnover=pd.Series(0.01, index=index),
    ))
    assert not verdict["gates"]["turnover_or_frequency"]["pass"]


def test_low_r2_losing_noise_fails_the_alpha_gate() -> None:
    index = _day_index(300)
    rng = np.random.default_rng(0)
    returns = pd.Series(rng.normal(-0.001, 0.01, len(index)), index=index)
    factors = pd.DataFrame(rng.normal(0, 0.01, (len(index), 5)), index=index, columns=["MKT", "SMB", "HML", "MOM", "LOWVOL"])
    fit = factor_alpha(returns, factors)
    assert not fit["pass"]
    assert fit["r2"] < 0.35


def test_strip_accounting_keeps_a_single_engine_column() -> None:
    index = _day_index(5)
    engines = pd.DataFrame({"net_return": 0.01}, index=index)
    kept = strip_accounting_columns(engines)
    assert list(kept.columns) == ["net_return"]
    wider = engines.assign(engine_a=0.02)
    assert list(strip_accounting_columns(wider).columns) == ["engine_a"]


def test_event_formulas_fire_on_complete_pit_rows_and_refuse_partial_tables() -> None:
    days = pd.bdate_range("2024-01-02", periods=40)
    bleed = []
    for i, day in enumerate(days):
        if i < 20:
            o, c, v = 10.0, 10.0, 100.0
        elif i < 30:
            # Steady ~10% drawdown over 10 sessions with shrunken trailing volume
            c = 10.0 - 0.10 * (i - 19)
            o = c + 0.05
            v = 100.0 if i < 25 else 40.0
        elif i == 30:
            # First yang: +6% (not limit-up), volume surge, closes above MA10
            o, c, v = 9.05, 9.54, 120.0
        else:
            o, c, v = 9.54, 9.54, 80.0
        bleed.append({"stock_code": "000001", "trade_date": day, "open": o, "close": c, "volume": v})
    bleed_df = pd.DataFrame(bleed)
    fired = slow_bleed_first_yang(bleed_df)
    assert list(fired["trade_date"]) == [days[30]]
    # Limit-up locked candle (>= 9.5%) must be rejected
    limit_up = bleed_df.copy()
    limit_up.loc[limit_up["trade_date"].eq(days[30]), "close"] = 9.90
    assert slow_bleed_first_yang(limit_up).empty

    close = np.full(len(days), 10.0)
    close[-6:] = [10.0, 9.5, 9.0, 8.2, 8.0, 8.5]
    margin_balance = np.full(len(days), 100.0)
    # Drop completes by T-1 so T-day close causally observes >=8% 5d drop via shift(1)
    margin_balance[-6:-1] = [96.0, 92.0, 88.0, 84.0, 80.0]
    margin_balance[-1] = 80.0
    margin = pd.DataFrame({
        "stock_code": "000001",
        "trade_date": days,
        "close": close,
        "margin_balance": margin_balance,
    })
    assert list(margin_liquidation_rebound(margin)["trade_date"]) == [days[-1]]
    # Same-day drop ONLY on T must NOT trigger on T (not published until T+1 pre-open)
    no_lag = margin.copy()
    no_lag["margin_balance"] = 100.0
    no_lag.loc[no_lag.index[-1], "margin_balance"] = 80.0
    assert margin_liquidation_rebound(no_lag).empty

    buyback = pd.DataFrame({
        "stock_code": ["000001"],
        "ann_date": ["2024-03-01"],
        "purpose": ["注销式回购"],
        "amount": [80_000_000],
    })
    assert len(cancellation_buybacks(buyback)) == 1
    reports = pd.DataFrame({
        "stock_code": ["000001"] * 4,
        "ann_date": ["2023-04-01", "2023-08-01", "2024-04-01", "2024-05-01"],
        "period": ["2022-12-31", "2023-06-30", "2023-12-31", "2023-12-31"],
        "net_profit": [-1.0, -2.0, 3.0, 3.2],
    })
    out_profit = distress_first_profit(reports)
    assert len(out_profit) == 1
    assert pd.Timestamp(out_profit["ann_date"].iloc[0]) == pd.Timestamp("2024-04-01")

    holders = pd.DataFrame({
        "stock_code": ["600000", "600000"],
        "ann_date": ["2024-03-31", "2024-08-31"],
        "holder_num": [100_000, 80_000],
        "total_mv": [20_000_000_000, 20_000_000_000],
    })
    assert len(holder_count_decline(holders)) == 1
    revisions = pd.DataFrame({
        "stock_code": ["600000"] * 3,
        "ann_date": ["2024-01-15", "2024-04-15", "2024-07-15"],
        "eps": [1.0, 1.1, 1.4],
    })
    assert len(analyst_revision_acceleration(revisions)) == 1
    import pytest
    with pytest.raises(ValueError):
        cancellation_buybacks(buyback.drop(columns=["ann_date"]))


def test_insider_cluster_fires_once_per_cooldown() -> None:
    events = pd.DataFrame({
        "stock_code": ["000001", "000001", "000001"],
        "trade_date": ["2024-01-02", "2024-01-08", "2024-02-20"],
        "person": ["a", "b", "c"],
        "amount": [6_000_000, 6_000_000, 12_000_000],
    })
    clusters = insider_clusters(events)
    assert list(clusters["trade_date"].dt.strftime("%Y-%m-%d")) == ["2024-01-08"]
