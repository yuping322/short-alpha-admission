"""Tests for the micro-cap core (size factor) strategy (micro_cap_core.py)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission_extensions.strategies.micro_cap_core import (
    STRATEGY_VERSION,
    MAX_PRICE_CNY,
    build_micro_cap_core,
    _has_min_listing_history,
)
from short_alpha_admission_extensions.strategies.strategy_utils import weekly_rebalance_mask

N_STOCKS = 120
N_DAYS = 420  # > MIN_HISTORY_TRADING_DAYS (240) once weekends thinned by bdate_range


@pytest.fixture
def synthetic_panel() -> pd.DataFrame:
    np.random.seed(3)
    stocks = [f"stock_{i:04d}" for i in range(N_STOCKS)]
    base_prices = np.cumprod(1 + np.random.randn(N_DAYS, N_STOCKS) * 0.015, axis=0)
    base_prices = base_prices * (5 + np.arange(N_STOCKS) * 0.3)  # spread of price levels
    base_prices[base_prices < 1.0] = 1.0
    circ_mv = (1e8 + np.arange(N_STOCKS) * 5e7)  # ascending market cap by stock index
    dates = pd.bdate_range("2023-01-02", periods=N_DAYS)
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
                "volume_shares": 2_000_000.0,
                "amount_cny": max(p * 2_000_000.0, 25_000_000.0),
                "vwap": p * 0.998,
                "circ_mv_cny": circ_mv[si],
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
            if dataset_id == "daily_basic":
                return self._panel[["stock_code", "trade_date", "circ_mv_cny"]].copy()
            if dataset_id == "stk_limit":
                out = self._panel[["stock_code", "trade_date", "close"]].copy()
                out["up_limit"] = out["close"] * 1.1
                out["down_limit"] = out["close"] * 0.9
                return out.drop(columns=["close"])
            if dataset_id == "st_flags_pit":
                out = self._panel[["stock_code", "trade_date"]].copy()
                out["is_st_pit"] = False
                return out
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


class TestWeeklyRebalanceMask:
    def test_one_true_per_week(self):
        dates = pd.Series(pd.bdate_range("2024-01-01", periods=20))  # 4 ISO weeks
        mask = weekly_rebalance_mask(dates)
        frame = pd.DataFrame({"trade_date": dates, "keep": mask})
        weekly_counts = frame[frame["keep"]].groupby(
            pd.to_datetime(frame.loc[frame["keep"], "trade_date"]).dt.isocalendar().week
        ).size()
        assert (weekly_counts == 1).all()

    def test_picks_earliest_day_of_week(self):
        dates = pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04"])  # Tue, Wed, Thu
        mask = weekly_rebalance_mask(pd.Series(dates))
        assert mask.tolist() == [True, False, False]


class TestHasMinHistory:
    def test_flags_true_only_after_threshold(self):
        panel = pd.DataFrame({"stock_code": ["a"] * 5})
        result = _has_min_listing_history(panel, min_days=3)
        assert result.tolist() == [False, False, True, True, True]

    def test_uses_pit_list_date_when_available(self):
        panel = pd.DataFrame({
            "stock_code": ["old", "new"],
            "trade_date": [pd.Timestamp("2026-03-02"), pd.Timestamp("2026-03-02")],
            "list_date": ["20200101", "20260115"],
        })
        result = _has_min_listing_history(panel, min_days=240)
        assert result.tolist() == [True, False]


class TestBuildMicroCapCore:
    def test_default_build(self, mock_provider, project_root):
        signals, daily = build_micro_cap_core(
            project_root, "2023-10-01", "2023-12-15", data_provider=mock_provider,
        )
        assert not signals.empty
        assert not daily.empty
        assert daily["strategy_id"].iloc[0] == "micro_cap_core_v1"
        assert daily["strategy_version"].iloc[0] == STRATEGY_VERSION

    def test_selection_favors_smaller_market_cap(self, mock_provider, project_root):
        """The synthetic fixture ranks circ_mv ascending by stock index; selected
        names on any given date should skew toward the low-index (small-cap) half."""
        signals, daily = build_micro_cap_core(
            project_root, "2023-10-01", "2023-12-15", top_n=20, data_provider=mock_provider,
        )
        assert not signals.empty
        indices = signals["stock_code"].str.extract(r"(\d+)")[0].astype(int)
        assert indices.median() < N_STOCKS / 2

    def test_price_ceiling_filter(self, synthetic_panel, mock_provider, project_root):
        """``close`` passes through normalise_signals as an extra column, so it
        can be checked directly without a re-merge (which would collide with
        the panel's own ``close`` column and suffix into close_x/close_y)."""
        signals, daily = build_micro_cap_core(
            project_root, "2023-10-01", "2023-12-15", data_provider=mock_provider,
        )
        if not signals.empty:
            assert "close" in signals.columns
            assert (signals["close"] <= MAX_PRICE_CNY).all()

    def test_only_weekly_dates_selected(self, mock_provider, project_root):
        signals, daily = build_micro_cap_core(
            project_root, "2023-10-01", "2023-12-15", data_provider=mock_provider,
        )
        if not signals.empty:
            iso_weeks = pd.to_datetime(signals["signal_date"]).dt.isocalendar()
            week_key = iso_weeks["year"].astype(str) + "-W" + iso_weeks["week"].astype(str)
            assert week_key.nunique() == signals["signal_date"].nunique()

    def test_empty_panel(self, project_root):
        class EmptyProvider(MarketDataProvider):
            def universe(self, pool, as_of=None):
                return []
            def read(self, dataset_id, request):
                return pd.DataFrame()
            def known_at(self, dataset_ids, dates):
                return pd.Series(dtype=str)

        signals, daily = build_micro_cap_core(
            project_root, "2023-10-01", "2023-12-15", data_provider=EmptyProvider(),
        )
        assert signals.empty
        assert daily.empty

    def test_weights_sum_to_one(self, mock_provider, project_root):
        signals, daily = build_micro_cap_core(
            project_root, "2023-10-01", "2023-12-15", data_provider=mock_provider,
        )
        if not signals.empty:
            sums = signals.groupby("signal_date")["target_weight"].sum()
            assert sums.between(0.99, 1.01).all()


class TestPITCompliance:
    def test_known_at_not_in_future(self, mock_provider, project_root):
        from short_alpha_admission.data.pit import validate_known_at

        signals, _ = build_micro_cap_core(
            project_root, "2023-10-01", "2023-12-15", data_provider=mock_provider,
        )
        if not signals.empty:
            violations = validate_known_at(signals)
            assert violations.empty


class TestRegistryIntegration:
    def test_registry_entry_resolves(self):
        from short_alpha_admission.plugins.registry import resolve_registry

        project_root = Path(__file__).resolve().parent.parent
        specs = resolve_registry(project_root, strategy_ids=["micro_cap_core_v1"])
        assert len(specs) == 1
        assert specs[0].hold_days == 5
        assert specs[0].card_path.exists()
