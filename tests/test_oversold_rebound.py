"""Tests for the right-side-confirmed oversold rebound strategy (oversold_rebound.py)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission.strategies.oversold_rebound import (
    STRATEGY_VERSION,
    MIN_CIRC_MV_CNY,
    build_oversold_rebound,
)

N_STOCKS = 5
# PAD is pure flat padding prepended so every date in the interesting
# window already has >= MIN_HISTORY_TRADING_DAYS (250) of trailing
# observed history in the read window -- otherwise the strategy's
# listing-age proxy filter excludes the whole window regardless of the
# MA55/right-side setup.
PAD = 260
N_DAYS = PAD + 250
# Phase boundaries engineered so the MA55 upcross and the 10d/60d-low
# right-side confirmation land on the SAME day (2023-11-13 in this fixture,
# verified by direct simulation): a long flat baseline lets MA55 track
# spot price closely, a steady multi-month decline drags MA55 down with
# price, and a sharp multi-day snapback crosses back above MA55 within 10
# days of the decline's low (so the 10-day low still equals the 60-day low).
FLAT_END = PAD + 150
DECLINE_END = PAD + 220
SNAPBACK_END = PAD + 226


@pytest.fixture
def synthetic_panel() -> pd.DataFrame:
    stocks = [f"stock_{i:04d}" for i in range(N_STOCKS)]
    dates = pd.bdate_range("2022-01-01", periods=N_DAYS)
    rows = []
    for si, s in enumerate(stocks):
        price = 20.0
        for di, d in enumerate(dates):
            if si < 2:
                # Engineered: flat -> steady decline -> sharp snapback ->
                # gentle continuation. Crosses back above MA55 with a fresh
                # right-side low confirmation.
                if di < FLAT_END:
                    pass
                elif di < DECLINE_END:
                    price *= 0.99
                elif di < SNAPBACK_END:
                    price *= 1.05
                else:
                    price *= 1.002
            else:
                # Noise names: perfectly flat, can never cross their own
                # trailing MA (close == ma55 once warmed up), so they must
                # never be selected regardless of any threshold looseness.
                pass
            rows.append({
                "stock_code": s, "trade_date": d,
                "open": price * 0.999, "high": price * 1.01, "low": price * 0.99,
                "close": price, "volume_shares": 1_000_000, "amount_cny": price * 1_000_000,
                "vwap": price, "circ_mv_cny": 60e8, "is_st_pit": False,
                "roe_waa": 0.05, "pub_date": d,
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
            if dataset_id == "st_flags_pit":
                return panel[["stock_code", "trade_date", "is_st_pit"]].copy()
            if dataset_id == "fina_indicator":
                out = panel[["stock_code", "trade_date", "roe_waa"]].copy()
                out["pub_date"] = out["trade_date"]
                out["stat_date"] = out["trade_date"]
                out["netprofit_yoy"] = 10.0
                out["ocf_to_profit"] = 1.0
                out["grossprofit_margin"] = 30.0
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


class TestBuildOversoldRebound:
    def test_detects_right_side_confirmed_names(self, mock_provider, project_root):
        signals, daily = build_oversold_rebound(
            project_root, "2023-11-01", "2023-11-20", data_provider=mock_provider,
        )
        assert not signals.empty
        assert daily["strategy_id"].iloc[0] == "oversold_rebound_v1"
        assert daily["strategy_version"].iloc[0] == STRATEGY_VERSION
        selected_ids = set(int(s.split("_")[1]) for s in signals["stock_code"].unique())
        assert selected_ids.issubset({0, 1})

    def test_no_selection_before_recovery(self, mock_provider, project_root):
        """The flat baseline phase (before the decline even starts) must select nothing."""
        signals, daily = build_oversold_rebound(
            project_root, "2023-02-01", "2023-04-01", data_provider=mock_provider,
        )
        assert signals.empty
        assert daily.empty

    def test_weights_sum_to_one(self, mock_provider, project_root):
        signals, _ = build_oversold_rebound(
            project_root, "2023-11-01", "2023-11-20", data_provider=mock_provider,
        )
        if not signals.empty:
            sums = signals.groupby("signal_date")["target_weight"].sum()
            assert sums.between(0.99, 1.01).all()

    def test_min_circ_mv_floor_excludes_small_names(self, project_root):
        """A name below the circ_mv floor must never be selected even with a perfect setup."""
        stocks = ["small_cap", "big_cap"]
        dates = pd.bdate_range("2022-01-01", periods=N_DAYS)
        rows = []
        for s in stocks:
            price = 20.0
            for di, d in enumerate(dates):
                if di < FLAT_END:
                    pass
                elif di < DECLINE_END:
                    price *= 0.99
                elif di < SNAPBACK_END:
                    price *= 1.05
                else:
                    price *= 1.002
                rows.append({
                    "stock_code": s, "trade_date": d,
                    "open": price * 0.999, "high": price * 1.01, "low": price * 0.99,
                    "close": price, "volume_shares": 1_000_000, "amount_cny": price * 1_000_000,
                    "vwap": price,
                    "circ_mv_cny": 10e8 if s == "small_cap" else 60e8,
                    "is_st_pit": False, "roe_waa": 0.05,
                })
        panel = pd.DataFrame(rows).sort_values(["stock_code", "trade_date"]).reset_index(drop=True)

        class Provider(MarketDataProvider):
            def universe(self, pool, as_of=None):
                return list(panel["stock_code"].unique())
            def read(self, dataset_id, request):
                p = panel
                if request.end is not None:
                    p = p[p["trade_date"] <= pd.Timestamp(request.end)]
                if dataset_id == "stock_daily":
                    return p[["stock_code", "trade_date", "open", "high", "low", "close",
                              "volume_shares", "amount_cny", "vwap"]].copy()
                if dataset_id == "daily_basic":
                    return p[["stock_code", "trade_date", "circ_mv_cny"]].copy()
                if dataset_id == "st_flags_pit":
                    return p[["stock_code", "trade_date", "is_st_pit"]].copy()
                if dataset_id == "fina_indicator":
                    out = p[["stock_code", "trade_date", "roe_waa"]].copy()
                    out["pub_date"] = out["trade_date"]
                    out["stat_date"] = out["trade_date"]
                    out["netprofit_yoy"] = 10.0
                    out["ocf_to_profit"] = 1.0
                    out["grossprofit_margin"] = 30.0
                    return out
                return pd.DataFrame()
            def known_at(self, dataset_ids, dates):
                if dates.empty:
                    return pd.Series(dtype=str)
                return pd.Series(pd.to_datetime(dates).map(lambda d: f"{d.date()}T18:00:00+08:00"), index=dates.index)

        signals, _ = build_oversold_rebound(
            project_root, "2023-11-01", "2023-11-20", data_provider=Provider(),
        )
        assert not signals.empty
        assert "small_cap" not in set(signals["stock_code"].unique())
        assert "big_cap" in set(signals["stock_code"].unique())

    def test_empty_panel(self, project_root):
        class EmptyProvider(MarketDataProvider):
            def universe(self, pool, as_of=None):
                return []
            def read(self, dataset_id, request):
                return pd.DataFrame()
            def known_at(self, dataset_ids, dates):
                return pd.Series(dtype=str)

        signals, daily = build_oversold_rebound(
            project_root, "2024-01-15", "2024-03-01", data_provider=EmptyProvider(),
        )
        assert signals.empty
        assert daily.empty


class TestPITCompliance:
    def test_known_at_not_in_future(self, mock_provider, project_root):
        from short_alpha_admission.pit import validate_known_at

        signals, _ = build_oversold_rebound(
            project_root, "2023-11-01", "2023-11-20", data_provider=mock_provider,
        )
        if not signals.empty:
            violations = validate_known_at(signals)
            assert violations.empty
