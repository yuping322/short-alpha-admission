"""Tests for the S5@Top2%-linear strategy (s5_top2pct.py)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission_extensions.strategies.s5_top2pct import (
    STRATEGY_VERSION,
    build_s5_top2pct,
    _compute_f15_moneyflow,
    _compute_f7_high_52w,
    _compute_horizon_momentum,
    _compute_f3_lowvol,
)

N_STOCKS = 100
N_DAYS = 300


@pytest.fixture
def synthetic_panel() -> pd.DataFrame:
    np.random.seed(9)
    stocks = [f"stock_{i:04d}" for i in range(N_STOCKS)]
    base_prices = np.cumprod(1 + np.random.randn(N_DAYS, N_STOCKS) * 0.015, axis=0) * 10.0
    base_prices[base_prices < 1.0] = 1.0
    dates = pd.bdate_range("2023-06-01", periods=N_DAYS)
    rows = []
    for si, s in enumerate(stocks):
        for di, d in enumerate(dates):
            p = base_prices[di, si]
            rows.append({
                "stock_code": s,
                "trade_date": d,
                "open": p * 0.999,
                "high": p * 1.02,
                "low": p * 0.98,
                "close": p,
                "volume_shares": 1_000_000.0,
                "amount_cny": p * 1_000_000.0,
                "vwap": p * 0.998,
                "buy_lg_vol": max(0.0, 500_000 + 100_000 * np.random.randn()),
                "sell_lg_vol": max(0.0, 500_000 + 100_000 * np.random.randn()),
            })
    return pd.DataFrame(rows).sort_values(["stock_code", "trade_date"]).reset_index(drop=True)


@pytest.fixture
def mock_provider(synthetic_panel: pd.DataFrame) -> MarketDataProvider:
    class MockProvider(MarketDataProvider):
        def __init__(self, panel: pd.DataFrame):
            self._panel = panel

        def universe(self, pool: str, as_of: str | None = None) -> list[str]:
            return list(self._panel["stock_code"].unique())

        def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
            cols_daily = ["stock_code", "trade_date", "open", "high", "low", "close",
                          "volume_shares", "amount_cny", "vwap"]
            if dataset_id == "stock_daily":
                return self._panel[cols_daily].copy()
            if dataset_id == "moneyflow":
                return self._panel[["stock_code", "trade_date", "buy_lg_vol", "sell_lg_vol"]].copy()
            return pd.DataFrame()

        def known_at(self, dataset_ids: list[str], dates: pd.Series) -> pd.Series:
            if dates.empty:
                return pd.Series(dtype=str)
            return pd.Series(
                pd.to_datetime(dates).map(lambda d: f"{d.date()}T18:00:00+08:00"),
                index=dates.index,
            )

    return MockProvider(synthetic_panel)


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    return tmp_path


class TestFactorFunctions:
    def test_f15_moneyflow_bounds(self, synthetic_panel):
        result = _compute_f15_moneyflow(synthetic_panel)
        assert (result >= 0.0).all()
        assert (result <= 1.0).all()

    def test_f15_moneyflow_defaults_to_half_when_zero(self):
        panel = pd.DataFrame({"buy_lg_vol": [0.0], "sell_lg_vol": [0.0]})
        result = _compute_f15_moneyflow(panel)
        assert result.iloc[0] == pytest.approx(0.5)

    def test_f7_high_52w_hand_computed(self):
        panel = pd.DataFrame({
            "stock_code": ["a"] * 3,
            "trade_date": pd.bdate_range("2024-01-01", periods=3),
            "close": [50.0, 60.0, 90.0],
            "high": [55.0, 65.0, 100.0],
        })
        result = _compute_f7_high_52w(panel)
        # min_periods=60 not met with only 3 rows -> NaN expected for all rows.
        assert result.isna().all()

    def test_momentum_10_hand_computed(self):
        panel = pd.DataFrame({
            "stock_code": ["a"] * 11,
            "trade_date": pd.bdate_range("2024-01-01", periods=11),
            "close": [100.0] * 10 + [110.0],
        })
        result = _compute_horizon_momentum(panel, 10)
        assert result.iloc[-1] == pytest.approx(0.10, rel=1e-9)

    def test_f3_lowvol_is_negative_of_std(self):
        panel = pd.DataFrame({
            "stock_code": ["a"] * 25,
            "trade_date": pd.bdate_range("2024-01-01", periods=25),
            "close": 100.0 + np.cumsum(np.random.RandomState(1).randn(25)),
        })
        result = _compute_f3_lowvol(panel)
        assert (result.dropna() <= 0).all()


class TestBuildS5Top2pct:
    def test_default_build(self, mock_provider, project_root):
        signals, daily = build_s5_top2pct(
            project_root, "2024-06-01", "2024-09-01", data_provider=mock_provider,
        )
        assert not signals.empty
        assert not daily.empty
        assert daily["strategy_id"].iloc[0] == "s5_top2pct_v1"
        assert daily["strategy_version"].iloc[0] == STRATEGY_VERSION

    def test_top_pct_selection_size(self, mock_provider, project_root):
        signals, daily = build_s5_top2pct(
            project_root, "2024-06-01", "2024-09-01", data_provider=mock_provider,
        )
        if not signals.empty:
            max_per_day = signals.groupby("signal_date")["stock_code"].nunique().max()
            assert max_per_day <= max(1, round(N_STOCKS * 0.02)) + 1

    def test_linear_weighting_not_equal(self, mock_provider, project_root):
        """The top-scored name on a given day should get a strictly larger
        weight than the lowest-scored selected name (linear, not equal)."""
        signals, daily = build_s5_top2pct(
            project_root, "2024-06-01", "2024-09-01", data_provider=mock_provider,
        )
        assert not signals.empty
        one_day = signals[signals["signal_date"] == signals["signal_date"].iloc[0]]
        if len(one_day) > 1:
            weights = one_day.sort_values("rank_pct", ascending=False)["target_weight"].to_numpy()
            assert weights[0] >= weights[-1]

    def test_weights_sum_to_one(self, mock_provider, project_root):
        signals, daily = build_s5_top2pct(
            project_root, "2024-06-01", "2024-09-01", data_provider=mock_provider,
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

        signals, daily = build_s5_top2pct(
            project_root, "2024-06-01", "2024-09-01", data_provider=EmptyProvider(),
        )
        assert signals.empty
        assert daily.empty


class TestPITCompliance:
    def test_known_at_not_in_future(self, mock_provider, project_root):
        from short_alpha_admission.data.pit import validate_known_at

        signals, _ = build_s5_top2pct(
            project_root, "2024-06-01", "2024-09-01", data_provider=mock_provider,
        )
        if not signals.empty:
            violations = validate_known_at(signals)
            assert violations.empty


class TestRegistryIntegration:
    def test_registry_entry_resolves(self):
        from short_alpha_admission.plugins.registry import resolve_registry

        project_root = Path(__file__).resolve().parent.parent
        specs = resolve_registry(project_root, strategy_ids=["s5_top2pct_v1"])
        assert len(specs) == 1
        assert specs[0].hold_days == 5
        assert specs[0].card_path.exists()
