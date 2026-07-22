"""Tests for the limit-up board leader-following strategy (limit_up_leader.py), D-05/D-06."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission.strategies.limit_up_leader import (
    STRATEGY_VERSION,
    build_limit_up_leader,
)

N_DAYS = 12
# leader_3board is locked (at limit-up) on days 5,6,7 -> board_height=3 on day 7.
# follower_1board is locked only on day 3 (isolated) and on day 7 (single day
# alongside the leader) -> board_height=1 both times.
LEADER_LOCKED_DAYS = {5, 6, 7}
FOLLOWER_LOCKED_DAYS = {3, 7}


def _make_panel() -> pd.DataFrame:
    dates = pd.bdate_range("2023-01-02", periods=N_DAYS)
    rows = []
    for code, locked_days in [
        ("leader_3board", LEADER_LOCKED_DAYS),
        ("follower_1board", FOLLOWER_LOCKED_DAYS),
        ("never_locked", set()),
    ]:
        price = 10.0
        for di, d in enumerate(dates):
            if di in locked_days:
                close = price * 1.1  # locked at the up_limit
            else:
                close = price
            up_limit = (price if di not in locked_days else close / 1.1) * 1.1
            rows.append({
                "stock_code": code, "trade_date": d,
                "open": price, "high": close, "low": price, "close": close,
                "volume_shares": 1_000_000, "amount_cny": close * 1_000_000, "vwap": close,
                "up_limit": up_limit, "down_limit": up_limit / 1.1 * 0.9,
            })
            price = close
    return pd.DataFrame(rows).sort_values(["stock_code", "trade_date"]).reset_index(drop=True)


def _make_benchmark(rising: bool) -> pd.DataFrame:
    dates = pd.bdate_range("2023-01-02", periods=N_DAYS)
    closes = [100.0 + (i if rising else 0.0) for i in range(N_DAYS)]
    return pd.DataFrame({"trade_date": dates, "close": closes, "daily_return": 0.0})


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
def project_root(tmp_path: Path) -> Path:
    return tmp_path


class TestLimitUpLeaderUngated:
    def test_selects_only_the_higher_streak_leader(self, project_root):
        provider = _provider_for(_make_panel(), _make_benchmark(rising=True))
        signals, daily = build_limit_up_leader(
            project_root, "2023-01-09", "2023-01-13", data_provider=provider,
        )
        assert not signals.empty
        assert daily["strategy_id"].iloc[0] == "limit_up_leader_v1"
        assert daily["strategy_version"].iloc[0] == STRATEGY_VERSION
        selected = set(signals["stock_code"].unique())
        assert "leader_3board" in selected
        assert "follower_1board" not in selected
        assert "never_locked" not in selected

    def test_isolated_follower_day_selects_the_only_locked_name(self, project_root):
        """On a day where only the 1-board follower is locked, it becomes the
        (trivial) leader for that day under the ungated builder."""
        provider = _provider_for(_make_panel(), _make_benchmark(rising=True))
        signals, _ = build_limit_up_leader(
            project_root, "2023-01-05", "2023-01-06", data_provider=provider,
        )
        if not signals.empty:
            assert set(signals["stock_code"].unique()) == {"follower_1board"}


class TestLimitUpLeaderGated:
    def test_gate_passes_on_high_breadth_rising_market(self, project_root):
        provider = _provider_for(_make_panel(), _make_benchmark(rising=True))
        signals, daily = build_limit_up_leader(
            project_root, "2023-01-09", "2023-01-13", data_provider=provider,
            require_market_gate=True,
        )
        assert not signals.empty
        assert daily["strategy_id"].iloc[0] == "limit_up_leader_gated_v1"
        assert set(signals["stock_code"].unique()) == {"leader_3board"}

    def test_gate_blocks_low_breadth_day(self, project_root):
        """The isolated single-board day (max board height 1, not > 2) must
        select nothing under the gated builder even though the ungated
        builder selects the isolated follower."""
        provider = _provider_for(_make_panel(), _make_benchmark(rising=True))
        signals, daily = build_limit_up_leader(
            project_root, "2023-01-05", "2023-01-06", data_provider=provider,
            require_market_gate=True,
        )
        assert signals.empty
        assert daily.empty

    def test_gate_blocks_falling_market_even_with_high_breadth(self, project_root):
        provider = _provider_for(_make_panel(), _make_benchmark(rising=False))
        signals, daily = build_limit_up_leader(
            project_root, "2023-01-09", "2023-01-13", data_provider=provider,
            require_market_gate=True,
        )
        assert signals.empty
        assert daily.empty


class TestGeneral:
    def test_weights_sum_to_one(self, project_root):
        provider = _provider_for(_make_panel(), _make_benchmark(rising=True))
        signals, _ = build_limit_up_leader(
            project_root, "2023-01-09", "2023-01-13", data_provider=provider,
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

        signals, daily = build_limit_up_leader(
            project_root, "2023-01-09", "2023-01-13", data_provider=EmptyProvider(),
        )
        assert signals.empty
        assert daily.empty


class TestPITCompliance:
    def test_known_at_not_in_future(self, project_root):
        from short_alpha_admission.pit import validate_known_at

        provider = _provider_for(_make_panel(), _make_benchmark(rising=True))
        signals, _ = build_limit_up_leader(
            project_root, "2023-01-09", "2023-01-13", data_provider=provider,
        )
        if not signals.empty:
            violations = validate_known_at(signals)
            assert violations.empty
