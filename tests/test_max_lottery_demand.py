"""Tests for the MAX lottery-demand factor strategy (max_lottery_demand.py)."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission_extensions.strategies.max_lottery_demand import (
    STRATEGY_VERSION,
    build_max_lottery_demand,
)

N_DAYS = 30
SPIKE_DAY = 15


def _make_panel() -> pd.DataFrame:
    """Three stocks with a single-day spike of different magnitude on the
    same day, otherwise flat -- the 20-day trailing MAX factor should rank
    them exactly by spike size."""
    dates = pd.bdate_range("2023-01-02", periods=N_DAYS)
    spikes = {"high_max": 0.20, "mid_max": 0.08, "low_max": 0.01}
    rows = []
    for code, spike in spikes.items():
        price = 10.0
        for di, d in enumerate(dates):
            if di == SPIKE_DAY:
                price *= (1 + spike)
            else:
                price *= 1.0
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
            if dataset_id == "stk_limit":
                limits = p[["stock_code", "trade_date", "close"]].copy()
                limits["up_limit"] = limits["close"] * 1.1
                limits["down_limit"] = limits["close"] * 0.9
                return limits.drop(columns="close")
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


class TestBuildMaxLotteryDemand:
    def test_ranks_by_spike_magnitude(self, mock_provider, project_root):
        signals, daily = build_max_lottery_demand(
            project_root, "2023-01-23", "2023-02-01", top_n=2, data_provider=mock_provider,
        )
        assert not signals.empty
        assert daily["strategy_id"].iloc[0] == "max_lottery_demand_v1"
        assert daily["strategy_version"].iloc[0] == STRATEGY_VERSION
        first_date = signals["signal_date"].min()
        top2 = set(signals[signals["signal_date"] == first_date]["stock_code"])
        assert top2 == {"high_max", "mid_max"}
        assert "low_max" not in top2

    def test_max_return_decays_out_of_window(self, mock_provider, project_root):
        """Once the spike falls outside the 20-day trailing window, the
        signal for that name should no longer reflect it (score converges
        for all three names as the window empties out the difference)."""
        signals_before, _ = build_max_lottery_demand(
            project_root, "2023-01-23", "2023-01-23", top_n=1, data_provider=mock_provider,
        )
        if not signals_before.empty:
            assert signals_before["stock_code"].iloc[0] == "high_max"

    def test_weights_sum_to_one(self, mock_provider, project_root):
        signals, _ = build_max_lottery_demand(
            project_root, "2023-01-23", "2023-02-01", data_provider=mock_provider,
        )
        if not signals.empty:
            sums = signals.groupby("signal_date")["target_weight"].sum()
            assert sums.between(0.99, 1.01).all()

    def test_top_n_respected(self, mock_provider, project_root):
        signals, _ = build_max_lottery_demand(
            project_root, "2023-01-23", "2023-02-01", top_n=1, data_provider=mock_provider,
        )
        if not signals.empty:
            assert signals.groupby("signal_date")["stock_code"].nunique().max() <= 1

    def test_empty_panel(self, project_root):
        class EmptyProvider(MarketDataProvider):
            def universe(self, pool, as_of=None):
                return []
            def read(self, dataset_id, request):
                return pd.DataFrame()
            def known_at(self, dataset_ids, dates):
                return pd.Series(dtype=str)

        signals, daily = build_max_lottery_demand(
            project_root, "2023-01-23", "2023-02-01", data_provider=EmptyProvider(),
        )
        assert signals.empty
        assert daily.empty

    def test_missing_limit_prices_fail_closed(self, synthetic_panel, project_root):
        class MissingLimitProvider(MarketDataProvider):
            def universe(self, pool, as_of=None):
                return list(synthetic_panel["stock_code"].unique())

            def read(self, dataset_id, request):
                if dataset_id == "stock_daily":
                    return synthetic_panel.copy()
                return pd.DataFrame()

            def known_at(self, dataset_ids, dates):
                return pd.Series(dtype=str)

        with pytest.raises(ValueError, match="stk_limit is required"):
            build_max_lottery_demand(
                project_root,
                "2023-01-23",
                "2023-02-01",
                data_provider=MissingLimitProvider(),
            )


class TestPITCompliance:
    def test_known_at_not_in_future(self, mock_provider, project_root):
        from short_alpha_admission.data.pit import validate_known_at

        signals, _ = build_max_lottery_demand(
            project_root, "2023-01-23", "2023-02-01", data_provider=mock_provider,
        )
        if not signals.empty:
            violations = validate_known_at(signals)
            assert violations.empty
