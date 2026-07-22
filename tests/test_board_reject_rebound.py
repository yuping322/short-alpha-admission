"""Tests for the same-day board-touch-and-reject rebound strategy (board_reject_rebound.py)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission.strategies.board_reject_rebound import (
    STRATEGY_VERSION,
    build_board_reject_rebound,
)

N_DAYS = 60
EVENT_DAY = 45  # "yesterday" (t-1): the touch-and-reject candle
SIGNAL_DAY = 46  # "today" (t): the day the signal fires


def _make_benchmark() -> pd.DataFrame:
    """Compounding uptrend so the MACD-histogram-not-falling gate stays
    True for a long, stable stretch (verified by direct simulation)."""
    dates = pd.bdate_range("2023-01-02", periods=N_DAYS)
    close = [100.0 * (1.03 ** i) for i in range(N_DAYS)]
    return pd.DataFrame({"trade_date": dates, "close": close, "daily_return": 0.03})


def _make_panel() -> pd.DataFrame:
    dates = pd.bdate_range("2023-01-02", periods=N_DAYS)
    rows = []
    for code in ["clean_reject", "long_shadow_reject", "no_touch"]:
        for di, d in enumerate(dates):
            base = 10.0
            if di == EVENT_DAY and code == "clean_reject":
                # Touched the limit, closed below it, green candle, small
                # upper shadow: high==up_limit, close close to high, open
                # well below close.
                open_p, close_p, high_p, low_p = 10.5, 10.9, 11.0, 10.4
                up_limit = 11.0
            elif di == EVENT_DAY and code == "long_shadow_reject":
                # Touched and closed below, still green, but a long upper
                # shadow (heavy same-day selling into the high) -- must be
                # excluded.
                open_p, close_p, high_p, low_p = 9.8, 10.0, 11.0, 9.5
                up_limit = 11.0
            else:
                open_p = close_p = high_p = low_p = base
                up_limit = base * 1.1
            rows.append({
                "stock_code": code, "trade_date": d,
                "open": open_p, "high": high_p, "low": low_p, "close": close_p,
                "volume_shares": 1_000_000, "amount_cny": close_p * 1_000_000, "vwap": close_p,
                "up_limit": up_limit, "down_limit": up_limit / 1.1 * 0.9,
            })
    return pd.DataFrame(rows).sort_values(["stock_code", "trade_date"]).reset_index(drop=True)


def _provider_for(panel: pd.DataFrame, benchmark: pd.DataFrame) -> MarketDataProvider:
    class MockProvider(MarketDataProvider):
        def universe(self, pool, as_of=None):
            return list(panel["stock_code"].unique())

        def read(self, dataset_id, request):
            p = panel
            b = benchmark
            if request.end is not None:
                p = p[p["trade_date"] <= pd.Timestamp(request.end)]
                b = b[b["trade_date"] <= pd.Timestamp(request.end)]
            if dataset_id == "stock_daily":
                cols = ["stock_code", "trade_date", "open", "high", "low", "close",
                        "volume_shares", "amount_cny", "vwap"]
                return p[cols].copy()
            if dataset_id == "stk_limit":
                return p[["stock_code", "trade_date", "up_limit", "down_limit"]].copy()
            if dataset_id == "benchmark_csi1000":
                return b.copy()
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
def mock_provider() -> MarketDataProvider:
    return _provider_for(_make_panel(), _make_benchmark())


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    return tmp_path


class TestBuildBoardRejectRebound:
    def test_clean_reject_selected_long_shadow_excluded(self, mock_provider, project_root):
        signals, daily = build_board_reject_rebound(
            project_root, "2023-03-06", "2023-03-10", data_provider=mock_provider,
        )
        assert not signals.empty
        assert daily["strategy_id"].iloc[0] == "board_reject_rebound_v1"
        assert daily["strategy_version"].iloc[0] == STRATEGY_VERSION
        selected = set(signals["stock_code"].unique())
        assert "clean_reject" in selected
        assert "long_shadow_reject" not in selected
        assert "no_touch" not in selected

    def test_no_selection_without_prior_touch_event(self, mock_provider, project_root):
        signals, daily = build_board_reject_rebound(
            project_root, "2023-01-16", "2023-01-20", data_provider=mock_provider,
        )
        assert signals.empty
        assert daily.empty

    def test_weights_sum_to_one(self, mock_provider, project_root):
        signals, _ = build_board_reject_rebound(
            project_root, "2023-03-06", "2023-03-10", data_provider=mock_provider,
        )
        if not signals.empty:
            sums = signals.groupby("signal_date")["target_weight"].sum()
            assert sums.between(0.99, 1.01).all()

    def test_gate_blocks_when_benchmark_is_flat(self, project_root):
        """The same stock-level event, with a flat (non-rising) benchmark,
        must not pass the market gate."""
        flat_benchmark = pd.DataFrame({
            "trade_date": pd.bdate_range("2023-01-02", periods=N_DAYS),
            "close": [100.0] * N_DAYS,
            "daily_return": 0.0,
        })
        provider = _provider_for(_make_panel(), flat_benchmark)
        signals, daily = build_board_reject_rebound(
            project_root, "2023-03-06", "2023-03-10", data_provider=provider,
        )
        assert signals.empty
        assert daily.empty

    def test_empty_panel(self, project_root):
        class EmptyProvider(MarketDataProvider):
            def universe(self, pool, as_of=None):
                return []
            def read(self, dataset_id, request):
                return pd.DataFrame()
            def known_at(self, dataset_ids, dates):
                return pd.Series(dtype=str)

        signals, daily = build_board_reject_rebound(
            project_root, "2023-03-06", "2023-03-10", data_provider=EmptyProvider(),
        )
        assert signals.empty
        assert daily.empty


class TestPITCompliance:
    def test_known_at_not_in_future(self, mock_provider, project_root):
        from short_alpha_admission.pit import validate_known_at

        signals, _ = build_board_reject_rebound(
            project_root, "2023-03-06", "2023-03-10", data_provider=mock_provider,
        )
        if not signals.empty:
            violations = validate_known_at(signals)
            assert violations.empty
