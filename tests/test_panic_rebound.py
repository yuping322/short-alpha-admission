"""Tests for the panic-sell rebound strategy (panic_rebound.py)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission_extensions.strategies.panic_rebound import (
    STRATEGY_VERSION,
    build_panic_rebound,
)

N_STOCKS = 30
N_DAYS = 90


@pytest.fixture
def synthetic_panel() -> pd.DataFrame:
    np.random.seed(11)
    stocks = [f"stock_{i:04d}" for i in range(N_STOCKS)]
    dates = pd.bdate_range("2024-01-01", periods=N_DAYS)
    rows = []
    for si, s in enumerate(stocks):
        price = 10.0 + si * 0.5
        for di, d in enumerate(dates):
            # Engineer a market-wide panic + drawdown cluster around day 60
            # for the bottom-mcap names (small si) so the panic gate and
            # drawdown threshold both fire deterministically.
            if 55 <= di <= 60 and si < 10:
                price *= 0.90
                open_p = price * 1.03
                close_p = price
            else:
                drift = 1 + 0.001 * np.random.randn()
                price *= drift
                open_p = price * 0.999
                close_p = price
            rows.append({
                "stock_code": s,
                "trade_date": d,
                "open": open_p,
                "high": max(open_p, close_p) * 1.01,
                "low": min(open_p, close_p) * 0.99,
                "close": close_p,
                "volume_shares": 1_000_000,
                "amount_cny": close_p * 1_000_000,
                "vwap": close_p,
                "circ_mv_cny": (si + 1) * 1e8,  # smaller si -> smaller mcap -> in pool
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
            panel = self._panel
            if request.end is not None:
                panel = panel[panel["trade_date"] <= pd.Timestamp(request.end)]
            if dataset_id == "stock_daily":
                cols = ["stock_code", "trade_date", "open", "high", "low", "close",
                        "volume_shares", "amount_cny", "vwap"]
                return panel[cols].copy()
            if dataset_id == "daily_basic":
                return panel[["stock_code", "trade_date", "circ_mv_cny"]].copy()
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


class TestBuildPanicRebound:
    def test_detects_engineered_panic_cluster(self, mock_provider, project_root):
        signals, daily = build_panic_rebound(
            project_root, "2024-03-01", "2024-04-01", data_provider=mock_provider,
        )
        assert not signals.empty
        assert not daily.empty
        assert daily["strategy_id"].iloc[0] == "panic_rebound_v1"
        assert daily["strategy_version"].iloc[0] == STRATEGY_VERSION
        # Only the engineered bottom-mcap crash names should ever be selected.
        selected_ids = set(int(s.split("_")[1]) for s in signals["stock_code"].unique())
        assert selected_ids.issubset(set(range(10)))

    def test_top_n_respected(self, mock_provider, project_root):
        signals, daily = build_panic_rebound(
            project_root, "2024-03-01", "2024-04-01", top_n=3, data_provider=mock_provider,
        )
        if not signals.empty:
            assert signals.groupby("signal_date")["stock_code"].nunique().max() <= 3

    def test_weights_sum_to_one(self, mock_provider, project_root):
        signals, daily = build_panic_rebound(
            project_root, "2024-03-01", "2024-04-01", data_provider=mock_provider,
        )
        if not signals.empty:
            sums = signals.groupby("signal_date")["target_weight"].sum()
            assert sums.between(0.99, 1.01).all()

    def test_sparse_single_stock_does_not_concentrate_full_sleeve(self, synthetic_panel, project_root):
        """When only n=1 stock passes the drawdown filter on a panic day (top_n=5),
        target_weight must be capped at 1/top_n = 0.20 (1.0% on a 5% sleeve),
        never 1.0 (5.0% concentration), leaving 80% of the sleeve as CASH."""
        panel = synthetic_panel.copy()
        # Keep broad pool panic (close < open and close < prev_close) on crash days,
        # but only allow stock_0000 to breach the -22% drawdown threshold.
        dates = sorted(panel["trade_date"].unique())
        crash_dates = set(dates[55:61])
        mask_other = panel["trade_date"].isin(crash_dates) & (panel["stock_code"] != "stock_0000")
        # Give non-stock_0000 names a small -1% daily drop (triggers panic ratio >= 0.85,
        # but cumulative 6-day drawdown is ~-6%, well above -22%).
        for code in panel.loc[mask_other, "stock_code"].unique():
            sub_idx = panel.index[(panel["stock_code"] == code) & panel["trade_date"].isin(crash_dates)]
            base = float(panel.loc[panel["stock_code"] == code, "close"].iloc[54])
            for step, idx in enumerate(sub_idx, start=1):
                c = base * (0.99 ** step)
                panel.loc[idx, "open"] = c * 1.005
                panel.loc[idx, "close"] = c
                panel.loc[idx, "high"] = c * 1.01
                panel.loc[idx, "low"] = c * 0.99
                panel.loc[idx, "vwap"] = c

        class SingleEligibleProvider(MarketDataProvider):
            def universe(self, pool: str, as_of: str | None = None) -> list[str]:
                return list(panel["stock_code"].unique())

            def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
                df = panel
                if request.end is not None:
                    df = df[df["trade_date"] <= pd.Timestamp(request.end)]
                if dataset_id == "stock_daily":
                    return df[["stock_code", "trade_date", "open", "high", "low", "close",
                               "volume_shares", "amount_cny", "vwap"]].copy()
                if dataset_id == "daily_basic":
                    return df[["stock_code", "trade_date", "circ_mv_cny"]].copy()
                return pd.DataFrame()

            def known_at(self, dataset_ids: list[str], dates_s: pd.Series) -> pd.Series:
                return pd.Series(
                    pd.to_datetime(dates_s).map(lambda d: f"{d.date()}T18:00:00+08:00"),
                    index=dates_s.index,
                )

        signals, _ = build_panic_rebound(
            project_root, "2024-03-01", "2024-04-01", top_n=5, data_provider=SingleEligibleProvider(),
        )
        assert not signals.empty
        assert set(signals["stock_code"].unique()) == {"stock_0000"}
        # n=1 with top_n=5 -> 0.20 sleeve weight (1.0% on a 5% sleeve), NOT 1.0 (5.0%)
        assert np.allclose(signals["target_weight"], 0.20)
        assert (signals["target_weight"] * 0.05 <= 0.015).all()

    def test_no_selection_without_panic(self, mock_provider, project_root):
        """A quiet window well before the engineered crash should select nothing."""
        signals, daily = build_panic_rebound(
            project_root, "2024-01-15", "2024-02-15", data_provider=mock_provider,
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

        signals, daily = build_panic_rebound(
            project_root, "2024-03-01", "2024-04-01", data_provider=EmptyProvider(),
        )
        assert signals.empty
        assert daily.empty


class TestPITCompliance:
    def test_known_at_not_in_future(self, mock_provider, project_root):
        from short_alpha_admission.data.pit import validate_known_at

        signals, _ = build_panic_rebound(
            project_root, "2024-03-01", "2024-04-01", data_provider=mock_provider,
        )
        if not signals.empty:
            violations = validate_known_at(signals)
            assert violations.empty
