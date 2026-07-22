"""Tests for the first-board low-open gap entry strategy (first_board_low_open.py)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission.strategies.first_board_low_open import (
    STRATEGY_VERSION,
    build_first_board_low_open,
)

N_DAYS = 90
BOUNCE_DAY = 70  # "yesterday" (t-1) in the source's framing
GAP_DAY = 71     # "today" (t)
STEEP_START = BOUNCE_DAY - 15  # steep final approach so the last-15-day
                                # range is wide enough that even a +15%
                                # pool-B bounce keeps relative position
                                # under the 0.3/0.5 thresholds (verified by
                                # direct simulation -- a uniform decay rate
                                # for the whole decline gives a self-similar
                                # last-15-day shape regardless of duration,
                                # so duration alone does not widen it).


def _build_stock(pattern: str) -> tuple[list[float], list[float]]:
    """Returns (opens, closes) for one of: 'pool_a', 'pool_b', 'control'."""
    price = 20.0
    opens: list[float] = []
    closes: list[float] = []
    for di in range(N_DAYS):
        if di < STEEP_START:
            price *= 0.995  # mild initial decline
            o, c = price * 1.005, price
        elif di < BOUNCE_DAY:
            price *= 0.90  # steep final approach -> wide last-15-day range
            o, c = price * 1.005, price
        elif di == BOUNCE_DAY:
            if pattern == "pool_a":
                c = price * 1.05  # yesterday +5% (within [4,6])
            elif pattern == "pool_b":
                c = price * 1.15  # yesterday +15% (within [9,22])
            else:
                c = price * 1.0  # control: no bounce at all
            o = price * 0.999
            price = c
        elif di == GAP_DAY:
            if pattern == "pool_a":
                o = price * 1.005  # today gap +0.5% (within [0,1])
            elif pattern == "pool_b":
                o = price * 0.965  # today gap -3.5% (within [-4,-3])
            else:
                o = price * 1.0
            c = price
            price = c
        else:
            o, c = price * 1.0, price
        opens.append(o)
        closes.append(c)
    return opens, closes


def _make_panel() -> pd.DataFrame:
    dates = pd.bdate_range("2023-01-02", periods=N_DAYS)
    rows = []
    for code, pattern in [("pool_a_stock", "pool_a"), ("pool_b_stock", "pool_b"), ("control_stock", "control")]:
        opens, closes = _build_stock(pattern)
        for d, o, c in zip(dates, opens, closes):
            rows.append({
                "stock_code": code, "trade_date": d,
                "open": o, "high": max(o, c) * 1.01, "low": min(o, c) * 0.99,
                "close": c, "volume_shares": 1_000_000, "amount_cny": c * 1_000_000, "vwap": c,
            })
    panel = pd.DataFrame(rows).sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    panel["up_limit"] = panel["close"] * 1.1
    panel["down_limit"] = panel["close"] * 0.9
    return panel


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
            if dataset_id == "stk_limit":
                return p[["stock_code", "trade_date", "up_limit", "down_limit"]].copy()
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


class TestBuildFirstBoardLowOpen:
    def test_pool_a_and_pool_b_detected(self, mock_provider, project_root):
        signals, daily = build_first_board_low_open(
            project_root, "2023-04-06", "2023-04-17", data_provider=mock_provider,
        )
        assert not signals.empty
        assert daily["strategy_id"].iloc[0] == "first_board_low_open_v1"
        assert daily["strategy_version"].iloc[0] == STRATEGY_VERSION
        selected = set(signals["stock_code"].unique())
        assert selected == {"pool_a_stock", "pool_b_stock"}
        assert "control_stock" not in selected

    def test_pool_tags_assigned_correctly(self, mock_provider, project_root):
        signals, _ = build_first_board_low_open(
            project_root, "2023-04-06", "2023-04-17", data_provider=mock_provider,
        )
        by_stock = signals.set_index("stock_code")
        if "pool_a_stock" in by_stock.index:
            assert by_stock.loc["pool_a_stock", "pool_tag"] == "pool_a_weak_chase"
        if "pool_b_stock" in by_stock.index:
            assert by_stock.loc["pool_b_stock", "pool_tag"] == "pool_b_first_board"

    def test_no_selection_before_gap_day(self, mock_provider, project_root):
        signals, daily = build_first_board_low_open(
            project_root, "2023-01-03", "2023-02-15", data_provider=mock_provider,
        )
        assert signals.empty
        assert daily.empty

    def test_weights_sum_to_one(self, mock_provider, project_root):
        signals, _ = build_first_board_low_open(
            project_root, "2023-04-06", "2023-04-17", data_provider=mock_provider,
        )
        if not signals.empty:
            sums = signals.groupby("signal_date")["target_weight"].sum()
            assert sums.between(0.99, 1.01).all()

    def test_hold_days_is_one(self, mock_provider, project_root):
        signals, _ = build_first_board_low_open(
            project_root, "2023-04-06", "2023-04-17", data_provider=mock_provider,
        )
        if not signals.empty:
            assert (signals["hold_days"] == 1).all()

    def test_empty_panel(self, project_root):
        class EmptyProvider(MarketDataProvider):
            def universe(self, pool, as_of=None):
                return []
            def read(self, dataset_id, request):
                return pd.DataFrame()
            def known_at(self, dataset_ids, dates):
                return pd.Series(dtype=str)

        signals, daily = build_first_board_low_open(
            project_root, "2023-04-06", "2023-04-17", data_provider=EmptyProvider(),
        )
        assert signals.empty
        assert daily.empty


class TestPITCompliance:
    def test_known_at_not_in_future(self, mock_provider, project_root):
        from short_alpha_admission.pit import validate_known_at

        signals, _ = build_first_board_low_open(
            project_root, "2023-04-06", "2023-04-17", data_provider=mock_provider,
        )
        if not signals.empty:
            violations = validate_known_at(signals)
            assert violations.empty
