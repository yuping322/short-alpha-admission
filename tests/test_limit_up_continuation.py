"""Tests for the limit-up-board continuation strategy (limit_up_continuation.py).

Streak arithmetic itself is tested in test_limit_up_ecology.py; these
tests focus on continuation-specific selection: eligible names must be
LOCKED at limit-up on the signal date (a genuine "still on board" bet),
unlike the sibling broken_board_reversal_v1 which requires the opposite.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission_extensions.strategies.limit_up_continuation import (
    STRATEGY_VERSION,
    MIN_STREAK,
    MAX_STREAK,
    build_limit_up_continuation,
)


@pytest.fixture
def synthetic_panel() -> pd.DataFrame:
    """~10% of stocks hit a 1-2 day limit-up streak (locked on days 10-11);
    rest trade normally."""
    np.random.seed(13)
    n_stocks = 40
    n_days = 60
    stocks = [f"stock_{i:04d}" for i in range(n_stocks)]
    dates = pd.bdate_range("2024-01-01", periods=n_days)
    rows = []
    for si, s in enumerate(stocks):
        price = 10.0
        streak_stock = si < 4  # first 4 stocks get engineered limit-up streaks
        for di, d in enumerate(dates):
            up_limit = round(price * 1.1, 4)
            if streak_stock and di in (10, 11):
                close = up_limit
            else:
                close = price * (1 + np.random.randn() * 0.01)
            rows.append({
                "stock_code": s, "trade_date": d,
                "open": price, "high": max(price, close), "low": min(price, close),
                "close": close, "volume_shares": 1_000_000.0, "amount_cny": close * 1_000_000.0,
                "vwap": close * 0.998, "up_limit": up_limit, "down_limit": round(price * 0.9, 4),
            })
            price = close
    return pd.DataFrame(rows)


@pytest.fixture
def mock_provider(synthetic_panel: pd.DataFrame) -> MarketDataProvider:
    class MockProvider(MarketDataProvider):
        def __init__(self, panel: pd.DataFrame):
            self._panel = panel

        def universe(self, pool: str, as_of: str | None = None) -> list[str]:
            return list(self._panel["stock_code"].unique())

        def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
            # Mirror LocalTushareProvider._date_filter's start/end bounds so
            # this mock behaves like production rather than always
            # returning the whole synthetic panel regardless of request.end.
            frame = self._panel
            if request.start:
                frame = frame[frame["trade_date"] >= pd.Timestamp(request.start)]
            if request.end:
                frame = frame[frame["trade_date"] <= pd.Timestamp(request.end)]
            cols_daily = ["stock_code", "trade_date", "open", "high", "low", "close",
                          "volume_shares", "amount_cny", "vwap"]
            if dataset_id == "stock_daily":
                return frame[cols_daily].copy()
            if dataset_id == "stk_limit":
                return frame[["stock_code", "trade_date", "up_limit", "down_limit"]].copy()
            return pd.DataFrame()

        def known_at(self, dataset_ids, dates):
            return pd.Series(dtype=str) if dates.empty else pd.Series(
                pd.to_datetime(dates).map(lambda d: f"{d.date()}T18:00:00+08:00"),
                index=dates.index,
            )

    return MockProvider(synthetic_panel)


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    return tmp_path


class TestBuildLimitUpContinuation:
    def test_default_build(self, mock_provider, project_root):
        # Window includes day-index 10-11 (2024-01-15, 2024-01-16), the
        # engineered streak itself -- continuation must fire ON those days.
        signals, daily = build_limit_up_continuation(
            project_root, "2024-01-15", "2024-01-17", data_provider=mock_provider,
        )
        assert not signals.empty
        assert daily["strategy_id"].iloc[0] == "limit_up_continuation_v1"
        assert daily["strategy_version"].iloc[0] == STRATEGY_VERSION

    def test_selected_names_are_the_engineered_streak_stocks(self, mock_provider, project_root):
        signals, daily = build_limit_up_continuation(
            project_root, "2024-01-15", "2024-01-17", data_provider=mock_provider,
        )
        assert not signals.empty
        selected_codes = set(signals["stock_code"].unique())
        assert selected_codes.issubset({"stock_0000", "stock_0001", "stock_0002", "stock_0003"})

    def test_all_selected_names_are_currently_locked(self, mock_provider, project_root):
        """``close`` and ``up_limit`` pass through normalise_signals as extra
        columns, so they can be checked directly without a re-merge (which
        would collide with the panel's own columns and suffix into _x/_y).
        Continuation must select names LOCKED on the signal date -- the
        opposite of what broken_board_reversal_v1 selects."""
        signals, daily = build_limit_up_continuation(
            project_root, "2024-01-15", "2024-01-17", data_provider=mock_provider,
        )
        assert not signals.empty
        assert {"close", "up_limit"}.issubset(signals.columns)
        locked = signals["close"].sub(signals["up_limit"]).abs().lt(1e-6)
        assert locked.all()

    def test_no_selection_after_board_breaks(self, mock_provider, project_root):
        """Day index 12 (2024-01-17) is the day AFTER the engineered streak
        ends -- these names must NOT appear on that signal date under
        continuation semantics (they belong to broken_board_reversal_v1 instead)."""
        signals, daily = build_limit_up_continuation(
            project_root, "2024-01-17", "2024-01-17", data_provider=mock_provider,
        )
        streak_codes = {"stock_0000", "stock_0001", "stock_0002", "stock_0003"}
        if not signals.empty:
            assert not streak_codes.intersection(set(signals["stock_code"].unique()))

    def test_score_equals_board_height(self, mock_provider, project_root):
        signals, daily = build_limit_up_continuation(
            project_root, "2024-01-15", "2024-01-17", data_provider=mock_provider,
        )
        if not signals.empty:
            assert signals["score"].between(MIN_STREAK, MAX_STREAK).all()

    def test_empty_when_no_limits_data(self, synthetic_panel, project_root):
        class NoLimitProvider(MarketDataProvider):
            def __init__(self, panel):
                self._panel = panel
            def universe(self, pool, as_of=None):
                return list(self._panel["stock_code"].unique())
            def read(self, dataset_id, request):
                if dataset_id == "stock_daily":
                    cols = ["stock_code", "trade_date", "open", "high", "low", "close",
                            "volume_shares", "amount_cny", "vwap"]
                    return self._panel[cols].copy()
                return pd.DataFrame()
            def known_at(self, dataset_ids, dates):
                return pd.Series(dtype=str)

        signals, daily = build_limit_up_continuation(
            project_root, "2024-01-15", "2024-01-17", data_provider=NoLimitProvider(synthetic_panel),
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

        signals, daily = build_limit_up_continuation(
            project_root, "2024-01-15", "2024-01-17", data_provider=EmptyProvider(),
        )
        assert signals.empty
        assert daily.empty


class TestPITCompliance:
    def test_known_at_not_in_future(self, mock_provider, project_root):
        from short_alpha_admission.data.pit import validate_known_at

        signals, _ = build_limit_up_continuation(
            project_root, "2024-01-15", "2024-01-17", data_provider=mock_provider,
        )
        if not signals.empty:
            violations = validate_known_at(signals)
            assert violations.empty


class TestRegistryIntegration:
    def test_registry_entry_resolves(self):
        from short_alpha_admission.plugins.registry import resolve_registry

        project_root = Path(__file__).resolve().parent.parent
        specs = resolve_registry(project_root, strategy_ids=["limit_up_continuation_v1"])
        assert len(specs) == 1
        assert specs[0].hold_days == 3
        assert specs[0].card_path.exists()
