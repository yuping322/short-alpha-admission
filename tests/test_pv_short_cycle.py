"""Tests for the price-volume short-cycle composite strategy (pv_short_cycle.py)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission_extensions.strategies.pv_short_cycle import (
    STRATEGY_VERSION,
    build_pv_short_cycle,
    _compute_f1_corr_close_vol,
    _compute_f2_short_term_rev,
    _compute_f3_vol_rel_mean,
    _compute_f4_team_coin,
)

N_STOCKS = 50
N_DAYS = 100


@pytest.fixture
def synthetic_panel() -> pd.DataFrame:
    np.random.seed(11)
    stocks = [f"stock_{i:04d}" for i in range(N_STOCKS)]
    base_prices = np.cumprod(1 + np.random.randn(N_DAYS, N_STOCKS) * 0.02, axis=0) * 10.0
    base_prices[base_prices < 1.0] = 1.0
    dates = pd.bdate_range("2024-01-01", periods=N_DAYS)
    rows = []
    for si, s in enumerate(stocks):
        for di, d in enumerate(dates):
            p = base_prices[di, si]
            rows.append({
                "stock_code": s,
                "trade_date": d,
                "open": p * (1 + np.random.randn() * 0.005),
                "high": p * 1.02,
                "low": p * 0.98,
                "close": p,
                "volume_shares": max(1000.0, 1_000_000 + 500_000 * np.random.randn()),
                "amount_cny": p * 1_000_000,
                "vwap": p * 0.995,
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
            if dataset_id == "stock_daily":
                return self._panel.copy()
            if dataset_id == "industry_pit":
                inds = {s: f"ind_{i % 5}" for i, s in enumerate(self._panel["stock_code"].unique())}
                rows = [{"stock_code": r.stock_code, "trade_date": r.trade_date,
                         "industry_l2": inds[r.stock_code]} for r in self._panel.itertuples()]
                return pd.DataFrame(rows)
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
    def test_f1_corr_close_vol_shape(self, synthetic_panel):
        result = _compute_f1_corr_close_vol(synthetic_panel)
        assert len(result) == len(synthetic_panel)

    def test_f2_short_term_rev_sign(self):
        """A strictly rising 6-point series should give a negative F2 (rank(-delta))."""
        panel = pd.DataFrame({
            "stock_code": ["a"] * 6,
            "trade_date": pd.bdate_range("2024-01-01", periods=6),
            "close": [10.0, 11.0, 12.0, 13.0, 14.0, 15.0],
        })
        result = _compute_f2_short_term_rev(panel)
        assert result.iloc[-1] < 0  # delta positive -> factor negative

    def test_f3_vol_rel_mean_shape(self, synthetic_panel):
        result = _compute_f3_vol_rel_mean(synthetic_panel)
        assert len(result) == len(synthetic_panel)
        assert result.dtype == float
        assert np.isfinite(result).all()

    def test_f4_team_coin_shape(self, synthetic_panel):
        result = _compute_f4_team_coin(synthetic_panel)
        assert len(result) == len(synthetic_panel)
        assert not result.isna().any()


class TestBuildPvShortCycle:
    def test_default_build(self, mock_provider, project_root):
        signals, daily = build_pv_short_cycle(
            project_root, "2024-03-01", "2024-05-15", data_provider=mock_provider,
        )
        assert not signals.empty
        assert not daily.empty
        assert daily["strategy_id"].iloc[0] == "pv_short_cycle_v1"
        assert daily["strategy_version"].iloc[0] == STRATEGY_VERSION
        assert signals["known_at"].notna().all()

    def test_top_n_respected(self, mock_provider, project_root):
        signals, daily = build_pv_short_cycle(
            project_root, "2024-03-01", "2024-05-15", top_n=10, data_provider=mock_provider,
        )
        if not signals.empty:
            assert signals.groupby("signal_date")["stock_code"].nunique().max() <= 10

    def test_missing_industry_fails_closed(self, synthetic_panel, project_root):
        class NoIndProvider(MarketDataProvider):
            def __init__(self, panel):
                self._panel = panel
            def universe(self, pool, as_of=None):
                return list(self._panel["stock_code"].unique())
            def read(self, dataset_id, request):
                if dataset_id == "stock_daily":
                    return self._panel.copy()
                return pd.DataFrame()
            def known_at(self, dataset_ids, dates):
                return pd.Series(dtype=str) if dates.empty else pd.Series(
                    pd.to_datetime(dates).map(lambda d: f"{d.date()}T18:00:00+08:00"),
                    index=dates.index,
                )

        with pytest.raises(ValueError, match="industry_pit is required"):
            build_pv_short_cycle(
                project_root, "2024-03-01", "2024-05-15",
                data_provider=NoIndProvider(synthetic_panel),
            )

    def test_empty_panel(self, project_root):
        class EmptyProvider(MarketDataProvider):
            def universe(self, pool, as_of=None):
                return []
            def read(self, dataset_id, request):
                return pd.DataFrame()
            def known_at(self, dataset_ids, dates):
                return pd.Series(dtype=str)

        signals, daily = build_pv_short_cycle(
            project_root, "2024-03-01", "2024-05-15", data_provider=EmptyProvider(),
        )
        assert signals.empty
        assert daily.empty

    def test_weights_sum_to_one(self, mock_provider, project_root):
        signals, daily = build_pv_short_cycle(
            project_root, "2024-03-01", "2024-05-15", data_provider=mock_provider,
        )
        if not signals.empty:
            sums = signals.groupby("signal_date")["target_weight"].sum()
            assert sums.between(0.99, 1.01).all()


class TestPITCompliance:
    def test_known_at_not_in_future(self, mock_provider, project_root):
        from short_alpha_admission.data.pit import validate_known_at

        signals, _ = build_pv_short_cycle(
            project_root, "2024-03-01", "2024-05-15", data_provider=mock_provider,
        )
        if not signals.empty:
            violations = validate_known_at(signals)
            assert violations.empty


class TestRegistryIntegration:
    def test_registry_entry_resolves(self):
        from short_alpha_admission.plugins.registry import resolve_registry

        project_root = Path(__file__).resolve().parent.parent
        specs = resolve_registry(project_root, strategy_ids=["pv_short_cycle_v1"])
        assert len(specs) == 1
        assert specs[0].hold_days == 5
        assert specs[0].card_path.exists()
