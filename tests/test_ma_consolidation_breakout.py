"""Tests for the MA-consolidation + 30-day-high breakout strategy (ma_consolidation_breakout.py)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission.strategies.ma_consolidation_breakout import (
    STRATEGY_VERSION,
    build_ma_consolidation_breakout,
)

N_DAYS = 200
BREAKOUT_DAY = 150


def _make_panel(stock_codes_and_mcap: dict[str, tuple[bool, float]]) -> pd.DataFrame:
    """stock_codes_and_mcap: {code: (is_breakout_engineered, circ_mv_cny)}."""
    dates = pd.bdate_range("2023-01-02", periods=N_DAYS)
    rows = []
    for code, (engineered, mcap) in stock_codes_and_mcap.items():
        price = 10.0
        for di, d in enumerate(dates):
            if engineered:
                if di < BREAKOUT_DAY:
                    price *= 1.0008  # slow steady rise: keeps MAs converged, range narrow
                elif di == BREAKOUT_DAY:
                    price *= 1.15  # single-day breakout above the 30-day high
                else:
                    price *= 1.001
            else:
                price *= 1.0008  # never breaks out: same slow drift forever
            open_p = price * 0.998
            close_p = price
            rows.append({
                "stock_code": code, "trade_date": d,
                "open": open_p, "high": max(open_p, close_p) * 1.005,
                "low": min(open_p, close_p) * 0.995, "close": close_p,
                "volume_shares": 1_000_000, "amount_cny": close_p * 1_000_000, "vwap": close_p,
                "circ_mv_cny": mcap, "pe": 15.0,
            })
    return pd.DataFrame(rows).sort_values(["stock_code", "trade_date"]).reset_index(drop=True)


@pytest.fixture
def synthetic_panel() -> pd.DataFrame:
    return _make_panel({
        "breakout_a": (True, 50e8),
        "breakout_b": (True, 80e8),
        "flat_never": (False, 60e8),
    })


def _provider_for(panel: pd.DataFrame) -> MarketDataProvider:
    class MockProvider(MarketDataProvider):
        def universe(self, pool, as_of=None):
            return list(panel["stock_code"].unique())

        def read(self, dataset_id, request):
            p = panel
            if request.end is not None:
                p = p[p["trade_date"] <= pd.Timestamp(request.end)]
            if dataset_id == "stock_daily":
                cols = ["stock_code", "trade_date", "open", "high", "low", "close",
                        "volume_shares", "amount_cny", "vwap"]
                return p[cols].copy()
            if dataset_id == "daily_basic":
                return p[["stock_code", "trade_date", "circ_mv_cny", "pe"]].copy()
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
def mock_provider(synthetic_panel: pd.DataFrame) -> MarketDataProvider:
    return _provider_for(synthetic_panel)


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    return tmp_path


class TestBuildMaConsolidationBreakout:
    def test_detects_breakout_day_only(self, mock_provider, project_root):
        signals, daily = build_ma_consolidation_breakout(
            project_root, "2023-07-20", "2023-08-10", data_provider=mock_provider,
        )
        assert not signals.empty
        assert daily["strategy_id"].iloc[0] == "ma_consolidation_breakout_v1"
        assert daily["strategy_version"].iloc[0] == STRATEGY_VERSION
        assert set(signals["stock_code"].unique()) == {"breakout_a", "breakout_b"}
        assert "flat_never" not in set(signals["stock_code"].unique())
        # The breakout only happens once (a single day), so exactly one
        # signal date should carry both engineered names.
        assert signals["signal_date"].nunique() == 1

    def test_mcap_tiebreak_ordering(self, mock_provider, project_root):
        """Higher circ_mv_cny must rank first when both breakout names qualify."""
        signals, _ = build_ma_consolidation_breakout(
            project_root, "2023-07-20", "2023-08-10", top_n=1, data_provider=mock_provider,
        )
        if not signals.empty:
            assert set(signals["stock_code"].unique()) == {"breakout_b"}

    def test_no_selection_before_breakout(self, mock_provider, project_root):
        signals, daily = build_ma_consolidation_breakout(
            project_root, "2023-03-01", "2023-05-01", data_provider=mock_provider,
        )
        assert signals.empty
        assert daily.empty

    def test_weights_sum_to_one(self, mock_provider, project_root):
        signals, _ = build_ma_consolidation_breakout(
            project_root, "2023-07-20", "2023-08-10", data_provider=mock_provider,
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

        signals, daily = build_ma_consolidation_breakout(
            project_root, "2023-07-20", "2023-08-10", data_provider=EmptyProvider(),
        )
        assert signals.empty
        assert daily.empty


class TestPITCompliance:
    def test_known_at_not_in_future(self, mock_provider, project_root):
        from short_alpha_admission.pit import validate_known_at

        signals, _ = build_ma_consolidation_breakout(
            project_root, "2023-07-20", "2023-08-10", data_provider=mock_provider,
        )
        if not signals.empty:
            violations = validate_known_at(signals)
            assert violations.empty
