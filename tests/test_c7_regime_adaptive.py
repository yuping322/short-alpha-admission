"""Tests for the C7 regime-adaptive multi-family strategy (c7_regime_adaptive.py)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission_extensions.strategies.c7_regime_adaptive import (
    STRATEGY_VERSION,
    FACTOR_COLUMNS,
    REGIME_PRIOR,
    build_c7_regime_adaptive,
    _classify_c7_regime,
    _compute_value,
    _compute_c7_momentum,
    _compute_reversal,
)
from short_alpha_admission_extensions.strategies.factor_utils import mature_daily_ic

N_STOCKS = 60
N_DAYS = 160


@pytest.fixture
def synthetic_panel() -> pd.DataFrame:
    np.random.seed(17)
    stocks = [f"stock_{i:04d}" for i in range(N_STOCKS)]
    base_prices = np.cumprod(1 + np.random.randn(N_DAYS, N_STOCKS) * 0.015, axis=0) * 10.0
    base_prices[base_prices < 1.0] = 1.0
    dates = pd.bdate_range("2024-01-01", periods=N_DAYS)
    rows = []
    for si, s in enumerate(stocks):
        for di, d in enumerate(dates):
            p = base_prices[di, si]
            rows.append({
                "stock_code": s, "trade_date": d,
                "open": p * 0.999, "high": p * 1.02, "low": p * 0.98, "close": p,
                "volume_shares": 1_000_000.0, "amount_cny": p * 1_000_000.0, "vwap": p * 0.998,
                "pb": max(0.1, 2.0 + np.random.randn()),
                "roe_waa": 0.10 + np.random.randn() * 0.02,
                "netprofit_yoy": 0.05 + np.random.randn() * 0.05,
                "ocf_to_profit": 1.0 + np.random.randn() * 0.2,
            })
    return pd.DataFrame(rows).sort_values(["stock_code", "trade_date"]).reset_index(drop=True)


@pytest.fixture
def synthetic_benchmark() -> pd.DataFrame:
    np.random.seed(19)
    n = 200
    dates = pd.bdate_range("2024-01-01", periods=n)
    ret = np.random.randn(n) * 0.01
    close = 5000.0 * np.cumprod(1 + ret)
    return pd.DataFrame({"trade_date": dates, "close": close, "daily_return": ret})


@pytest.fixture
def mock_provider(synthetic_panel: pd.DataFrame, synthetic_benchmark: pd.DataFrame) -> MarketDataProvider:
    class MockProvider(MarketDataProvider):
        def __init__(self, panel, benchmark):
            self._panel = panel
            self._benchmark = benchmark

        def universe(self, pool: str, as_of: str | None = None) -> list[str]:
            return list(self._panel["stock_code"].unique())

        def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
            if dataset_id == "stock_daily":
                cols = ["stock_code", "trade_date", "open", "high", "low", "close",
                        "volume_shares", "amount_cny", "vwap"]
                return self._panel[cols].copy()
            if dataset_id == "daily_basic":
                return self._panel[["stock_code", "trade_date", "pb"]].copy()
            if dataset_id == "fina_indicator":
                # Quarterly-shaped: one row per stock at the start of the panel,
                # pub_date at the very first trade_date so merge_asof has
                # something to carry forward for every subsequent date.
                first_date = self._panel["trade_date"].min()
                sub = self._panel[self._panel["trade_date"] == first_date]
                return pd.DataFrame({
                    "stock_code": sub["stock_code"].to_numpy(),
                    "pub_date": [first_date] * len(sub),
                    "stat_date": [first_date] * len(sub),
                    "roe_waa": sub["roe_waa"].to_numpy(),
                    "netprofit_yoy": sub["netprofit_yoy"].to_numpy(),
                    "ocf_to_profit": sub["ocf_to_profit"].to_numpy(),
                })
            if dataset_id == "benchmark_csi1000":
                return self._benchmark.copy()
            return pd.DataFrame()

        def known_at(self, dataset_ids, dates):
            return pd.Series(dtype=str) if dates.empty else pd.Series(
                pd.to_datetime(dates).map(lambda d: f"{d.date()}T18:00:00+08:00"),
                index=dates.index,
            )

    return MockProvider(synthetic_panel, synthetic_benchmark)


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    return tmp_path


class TestRegimeClassifier:
    def test_output_shape(self, synthetic_benchmark):
        result = _classify_c7_regime(synthetic_benchmark)
        assert len(result) == len(synthetic_benchmark)
        assert set(result.columns) == {"trade_date", "regime"}

    def test_regime_is_one_of_known_states(self, synthetic_benchmark):
        result = _classify_c7_regime(synthetic_benchmark)
        assert result["regime"].isin(["HIGH_VOL", "BEAR", "QUIET_UP", "QUIET_NORMAL"]).all()

    def test_strong_uptrend_classifies_as_quiet_up(self):
        # Smooth monotonic uptrend (efficiency ratio near 1) with low vol.
        n = 100
        dates = pd.bdate_range("2024-01-01", periods=n)
        close = 100.0 * (1.001 ** np.arange(n))
        ret = pd.Series(close).pct_change().fillna(0.0)
        benchmark = pd.DataFrame({"trade_date": dates, "close": close, "daily_return": ret})
        result = _classify_c7_regime(benchmark)
        assert result["regime"].iloc[-1] in ("QUIET_UP", "QUIET_NORMAL")

    def test_never_uses_future_volatility(self):
        """Regime at date t must be identical whether or not the benchmark
        series is truncated immediately after t (causal, expanding-only)."""
        n = 120
        dates = pd.bdate_range("2024-01-01", periods=n)
        np.random.seed(3)
        ret = np.random.randn(n) * 0.01
        close = 100.0 * np.cumprod(1 + ret)
        full = pd.DataFrame({"trade_date": dates, "close": close, "daily_return": ret})
        truncated = full.iloc[:80].copy()
        regime_full = _classify_c7_regime(full)
        regime_truncated = _classify_c7_regime(truncated)
        pd.testing.assert_series_equal(
            regime_full["regime"].iloc[:80].reset_index(drop=True),
            regime_truncated["regime"].reset_index(drop=True),
        )


class TestFactorFunctions:
    def test_value_is_negative_pb(self, synthetic_panel):
        result = _compute_value(synthetic_panel)
        expected = -synthetic_panel["pb"]
        pd.testing.assert_series_equal(result, expected, check_names=False)

    def test_momentum_shape(self, synthetic_panel):
        result = _compute_c7_momentum(synthetic_panel)
        assert len(result) == len(synthetic_panel)

    def test_reversal_is_negative_of_5d_return(self, synthetic_panel):
        result = _compute_reversal(synthetic_panel)
        raw = synthetic_panel.groupby("stock_code")["close"].pct_change(5)
        pd.testing.assert_series_equal(result.reset_index(drop=True), (-raw).reset_index(drop=True), check_names=False)

    def test_low_vol_stability_prefers_calmer_stock(self):
        from short_alpha_admission_extensions.strategies.c7_regime_adaptive import (
            _compute_low_vol_stability,
        )

        dates = pd.bdate_range("2024-01-01", periods=25)
        calm = 10.0 * (1.001 ** np.arange(25))
        wild = 10.0 * np.where(np.arange(25) % 2 == 0, 1.06, 0.94)
        panel = pd.DataFrame({
            "stock_code": ["calm"] * 25 + ["wild"] * 25,
            "trade_date": list(dates) + list(dates),
            "close": np.concatenate([calm, wild]),
            "amount_cny": 1e8,
        })
        scores = _compute_low_vol_stability(panel)
        last_calm = scores[panel["stock_code"] == "calm"].iloc[-1]
        last_wild = scores[panel["stock_code"] == "wild"].iloc[-1]
        assert last_calm > last_wild


class TestRegimePrior:
    def test_all_regimes_have_all_factors_and_sum_to_one(self):
        for regime, weights in REGIME_PRIOR.items():
            assert set(weights) == set(FACTOR_COLUMNS)
            assert sum(weights.values()) == pytest.approx(1.0)


def test_forward_ic_is_available_only_after_horizon():
    dates = pd.date_range("2024-01-01", periods=6, freq="D")
    daily_ic = pd.DataFrame({"factor_z": np.arange(4, dtype=float)}, index=dates[:4])
    matured = mature_daily_ic(daily_ic, pd.DatetimeIndex(dates), horizon=2)
    assert list(matured.index) == list(dates[2:6])
    assert matured["factor_z"].tolist() == [0.0, 1.0, 2.0, 3.0]


class TestBuildC7RegimeAdaptive:
    def test_default_build(self, mock_provider, project_root):
        signals, daily = build_c7_regime_adaptive(
            project_root, "2024-04-01", "2024-06-15", data_provider=mock_provider,
        )
        assert not signals.empty
        assert not daily.empty
        assert daily["strategy_id"].iloc[0] == "c7_regime_adaptive_v1"
        assert daily["strategy_version"].iloc[0] == STRATEGY_VERSION

    def test_top_n_respected(self, mock_provider, project_root):
        signals, daily = build_c7_regime_adaptive(
            project_root, "2024-04-01", "2024-06-15", top_n=10, data_provider=mock_provider,
        )
        if not signals.empty:
            assert signals.groupby("signal_date")["stock_code"].nunique().max() <= 10

    def test_weights_sum_to_one(self, mock_provider, project_root):
        signals, daily = build_c7_regime_adaptive(
            project_root, "2024-04-01", "2024-06-15", data_provider=mock_provider,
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

        signals, daily = build_c7_regime_adaptive(
            project_root, "2024-04-01", "2024-06-15", data_provider=EmptyProvider(),
        )
        assert signals.empty
        assert daily.empty

    def test_empty_benchmark_fails_closed(self, synthetic_panel, project_root):
        class NoBenchmarkProvider(MarketDataProvider):
            def __init__(self, panel):
                self._panel = panel
            def universe(self, pool, as_of=None):
                return list(self._panel["stock_code"].unique())
            def read(self, dataset_id, request):
                if dataset_id == "stock_daily":
                    cols = ["stock_code", "trade_date", "open", "high", "low", "close",
                            "volume_shares", "amount_cny", "vwap"]
                    return self._panel[cols].copy()
                if dataset_id == "benchmark_csi1000":
                    return pd.DataFrame()
                return pd.DataFrame()
            def known_at(self, dataset_ids, dates):
                return pd.Series(dtype=str)

        with pytest.raises(ValueError, match="benchmark_csi1000 is required"):
            build_c7_regime_adaptive(
                project_root,
                "2024-04-01",
                "2024-06-15",
                data_provider=NoBenchmarkProvider(synthetic_panel),
            )


class TestPITCompliance:
    def test_known_at_not_in_future(self, mock_provider, project_root):
        from short_alpha_admission.data.pit import validate_known_at

        signals, _ = build_c7_regime_adaptive(
            project_root, "2024-04-01", "2024-06-15", data_provider=mock_provider,
        )
        if not signals.empty:
            violations = validate_known_at(signals)
            assert violations.empty


class TestRegistryIntegration:
    def test_registry_entry_resolves(self):
        from short_alpha_admission.plugins.registry import resolve_registry

        project_root = Path(__file__).resolve().parent.parent
        specs = resolve_registry(project_root, strategy_ids=["c7_regime_adaptive_v1"])
        assert len(specs) == 1
        assert specs[0].hold_days == 10
        assert specs[0].card_path.exists()
