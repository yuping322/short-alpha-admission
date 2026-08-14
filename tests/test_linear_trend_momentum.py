"""Tests for the linear-regression trend-quality momentum strategy (linear_trend_momentum.py)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission_extensions.strategies.linear_trend_momentum import (
    STRATEGY_VERSION,
    _ols_trend_stats,
    TREND_WINDOW,
    build_linear_trend_momentum,
)
from short_alpha_admission_extensions.strategies.strategy_utils import weekly_rebalance_mask

N_DAYS = 250
TREND_SLOPE = 0.15
BASE_PRICE = 10.0


def _make_panel() -> pd.DataFrame:
    dates = pd.bdate_range("2023-01-02", periods=N_DAYS)
    rows = []
    for di, d in enumerate(dates):
        # trend_stock: clean linear uptrend, R2=1.0, slope/intercept
        # comfortably above the 0.005 threshold by the time the 180-day
        # volume window is satisfied (verified by direct simulation).
        trend_price = BASE_PRICE + TREND_SLOPE * di
        # flat_stock: never trends, R2 near 0 / slope near 0, must never qualify.
        flat_price = 20.0 + 0.001 * np.sin(di / 3.0)
        for code, price in [("trend_stock", trend_price), ("flat_stock", flat_price)]:
            rows.append({
                "stock_code": code, "trade_date": d,
                "open": price * 0.999, "high": price * 1.005, "low": price * 0.995,
                "close": price, "volume_shares": 1_000_000, "amount_cny": price * 1_000_000,
                "vwap": price,
            })
    return pd.DataFrame(rows).sort_values(["stock_code", "trade_date"]).reset_index(drop=True)


@pytest.fixture
def synthetic_panel() -> pd.DataFrame:
    return _make_panel()


@pytest.fixture
def mock_provider(synthetic_panel: pd.DataFrame) -> MarketDataProvider:
    class MockProvider(MarketDataProvider):
        def universe(self, pool, as_of=None):
            return list(synthetic_panel["stock_code"].unique())

        def read(self, dataset_id, request):
            p = synthetic_panel
            if request.end is not None:
                p = p[p["trade_date"] <= pd.Timestamp(request.end)]
            if dataset_id == "stock_daily":
                cols = ["stock_code", "trade_date", "open", "high", "low", "close",
                        "volume_shares", "amount_cny", "vwap"]
                return p[cols].copy()
            return pd.DataFrame()

        def known_at(self, dataset_ids, dates):
            if dates.empty:
                return pd.Series(dtype=str)
            return pd.Series(
                pd.to_datetime(dates).map(lambda d: f"{d.date()}T18:00:00+08:00"),
                index=dates.index,
            )

    return MockProvider()


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    return tmp_path


class TestOlsTrendStats:
    def test_perfect_linear_trend_r2_is_one(self):
        panel = pd.DataFrame({
            "stock_code": ["a"] * 130,
            "trade_date": pd.bdate_range("2023-01-02", periods=130),
            "close": [10.0 + 0.1 * i for i in range(130)],
        })
        stats = _ols_trend_stats(panel, TREND_WINDOW)
        last = stats.iloc[-1]
        assert last["trend_r2"] == pytest.approx(1.0, abs=1e-9)
        assert last["trend_slope"] == pytest.approx(0.1, rel=1e-6)

    def test_flat_series_has_near_zero_slope(self):
        panel = pd.DataFrame({
            "stock_code": ["a"] * 130,
            "trade_date": pd.bdate_range("2023-01-02", periods=130),
            "close": [10.0] * 130,
        })
        stats = _ols_trend_stats(panel, TREND_WINDOW)
        last = stats.iloc[-1]
        assert last["trend_slope"] == pytest.approx(0.0, abs=1e-9)


class TestWeeklyRebalanceMask:
    def test_only_first_day_of_week_true(self):
        dates = pd.bdate_range("2024-01-01", periods=10)  # Mon 1/1 .. Fri 1/12
        mask = weekly_rebalance_mask(pd.Series(dates))
        # 2024-01-01 is a Monday -> first trading day of week 1.
        assert mask.iloc[0]
        assert not mask.iloc[1]


class TestBuildLinearTrendMomentum:
    def test_detects_trend_stock_only(self, mock_provider, project_root):
        signals, daily = build_linear_trend_momentum(
            project_root, "2023-09-01", "2023-10-10", data_provider=mock_provider,
        )
        assert not signals.empty
        assert daily["strategy_id"].iloc[0] == "linear_trend_momentum_v1"
        assert daily["strategy_version"].iloc[0] == STRATEGY_VERSION
        assert set(signals["stock_code"].unique()) == {"trend_stock"}

    def test_no_selection_before_trend_window_filled(self, mock_provider, project_root):
        signals, daily = build_linear_trend_momentum(
            project_root, "2023-01-10", "2023-02-10", data_provider=mock_provider,
        )
        assert signals.empty
        assert daily.empty

    def test_top_n_respected(self, mock_provider, project_root):
        signals, _ = build_linear_trend_momentum(
            project_root, "2023-09-01", "2023-10-10", top_n=1, data_provider=mock_provider,
        )
        if not signals.empty:
            assert signals.groupby("signal_date")["stock_code"].nunique().max() <= 1

    def test_weights_sum_to_one(self, mock_provider, project_root):
        signals, _ = build_linear_trend_momentum(
            project_root, "2023-09-01", "2023-10-10", data_provider=mock_provider,
        )
        if not signals.empty:
            sums = signals.groupby("signal_date")["target_weight"].sum()
            assert sums.between(0.99, 1.01).all()

    def test_empty_panel(self, project_root):
        class EmptyProvider(MarketDataProvider):
            def universe(self, pool, as_of=None):
                return []
            def read(self, dataset_id, request):
                return pd.DataFrame()
            def known_at(self, dataset_ids, dates):
                return pd.Series(dtype=str)

        signals, daily = build_linear_trend_momentum(
            project_root, "2023-09-01", "2023-10-10", data_provider=EmptyProvider(),
        )
        assert signals.empty
        assert daily.empty


class TestPITCompliance:
    def test_known_at_not_in_future(self, mock_provider, project_root):
        from short_alpha_admission.data.pit import validate_known_at

        signals, _ = build_linear_trend_momentum(
            project_root, "2023-09-01", "2023-10-10", data_provider=mock_provider,
        )
        if not signals.empty:
            violations = validate_known_at(signals)
            assert violations.empty
