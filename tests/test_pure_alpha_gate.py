from __future__ import annotations

import numpy as np
import pandas as pd

from short_alpha_admission.research.event_formulas import double_low, insider_clusters
from short_alpha_admission.research.pure_alpha_gate import (
    GateSeries,
    evaluate_gate,
    newey_west_ols,
    profit_concentration,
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


def test_insider_cluster_fires_once_per_cooldown() -> None:
    events = pd.DataFrame({
        "stock_code": ["000001", "000001", "000001"],
        "trade_date": ["2024-01-02", "2024-01-08", "2024-02-20"],
        "person": ["a", "b", "c"],
        "amount": [6_000_000, 6_000_000, 12_000_000],
    })
    clusters = insider_clusters(events)
    assert list(clusters["trade_date"].dt.strftime("%Y-%m-%d")) == ["2024-01-08"]
