"""Tests for the CGO disposition-effect strategy (cgo_disposition.py)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission_extensions.strategies.cgo_disposition import (
    STRATEGY_VERSION,
    build_cgo_disposition,
    _reference_price,
    _compute_cgo,
)

N_STOCKS = 40
N_DAYS = 160


@pytest.fixture
def synthetic_panel() -> pd.DataFrame:
    np.random.seed(7)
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
                "open": p * 0.998,
                "high": p * 1.02,
                "low": p * 0.98,
                "close": p,
                "volume_shares": 1_000_000 + int(500_000 * np.random.randn()),
                "amount_cny": p * 1_000_000,
                "vwap": p * 0.995,
                "turnover_rate_f_pct": max(0.1, 2.0 + np.random.randn()),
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
                cols = ["stock_code", "trade_date", "open", "high", "low", "close",
                        "volume_shares", "amount_cny", "vwap"]
                return self._panel[cols].copy()
            if dataset_id == "daily_basic":
                return self._panel[["stock_code", "trade_date", "turnover_rate_f_pct"]].copy()
            if dataset_id == "stk_limit":
                out = self._panel[["stock_code", "trade_date", "close"]].copy()
                out["up_limit"] = out["close"] * 1.1
                out["down_limit"] = out["close"] * 0.9
                return out.drop(columns=["close"])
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


class TestReferencePrice:
    def test_reference_price_length_matches_panel(self, synthetic_panel):
        rp = _reference_price(synthetic_panel)
        assert len(rp) == len(synthetic_panel)

    def test_reference_price_only_uses_trailing_data(self):
        """RP at the first observation for a stock must be NaN (no history yet)."""
        panel = pd.DataFrame({
            "stock_code": ["a", "a", "a"],
            "trade_date": pd.bdate_range("2024-01-01", periods=3),
            "close": [10.0, 11.0, 12.0],
            "turnover_rate_f_pct": [2.0, 2.0, 2.0],
        })
        rp = _reference_price(panel, lookback=10)
        assert pd.isna(rp.iloc[0])
        assert not pd.isna(rp.iloc[1])

    def test_reference_price_hand_computed(self):
        """Two-stock, three-day fixture with hand-computed turnover weights."""
        panel = pd.DataFrame({
            "stock_code": ["a", "a", "a"],
            "trade_date": pd.bdate_range("2024-01-01", periods=3),
            "close": [10.0, 20.0, 30.0],
            "turnover_rate_f_pct": [10.0, 20.0, 0.0],
        })
        rp = _reference_price(panel, lookback=10)
        # t=2 (index 2): history = [close_1=20 (lag1, turn=20%), close_0=10 (lag2, turn=10%)]
        # weight_lag1 = turn_lag1 = 0.20; retention_lag1 = 1.0
        # weight_lag2 = turn_lag2 * (1 - turn_lag1) = 0.10 * (1 - 0.20) = 0.08
        expected = (0.20 * 20.0 + 0.08 * 10.0) / (0.20 + 0.08)
        assert rp.iloc[2] == pytest.approx(expected, rel=1e-9)


class TestComputeCGO:
    def test_cgo_positive_when_above_reference(self):
        panel = pd.DataFrame({
            "stock_code": ["a"] * 5,
            "trade_date": pd.bdate_range("2024-01-01", periods=5),
            "close": [10.0, 10.0, 10.0, 10.0, 50.0],
            "turnover_rate_f_pct": [5.0] * 5,
        })
        cgo = _compute_cgo(panel, lookback=10)
        assert cgo.iloc[-1] > 0

    def test_cgo_split_immunity_via_adjusted_close(self):
        """A 10-for-10 stock split (raw close 20 -> 10 with pct_change=0) must not create a fake -100% CGO."""
        panel = pd.DataFrame({
            "stock_code": ["a"] * 5,
            "trade_date": pd.bdate_range("2024-01-01", periods=5),
            "close": [20.0, 20.0, 20.0, 10.0, 10.0],
            "pct_change": [0.0, 0.0, 0.0, 0.0, 0.0],
            "turnover_rate_f_pct": [5.0] * 5,
        })
        cgo = _compute_cgo(panel, lookback=10)
        assert cgo.iloc[-1] == pytest.approx(0.0, abs=1e-9)


class TestBuildCgoDisposition:
    def test_default_build(self, mock_provider, project_root):
        signals, daily = build_cgo_disposition(
            project_root, "2024-06-01", "2024-10-01", data_provider=mock_provider,
        )
        assert not signals.empty
        assert not daily.empty
        assert daily["strategy_id"].iloc[0] == "cgo_disposition_v1"
        assert daily["strategy_version"].iloc[0] == STRATEGY_VERSION
        assert signals["known_at"].notna().all()

    def test_d10_variant_strategy_id(self, mock_provider, project_root):
        signals, daily = build_cgo_disposition(
            project_root, "2024-06-01", "2024-10-01", hold_days=10, data_provider=mock_provider,
        )
        assert not signals.empty
        assert daily["strategy_id"].iloc[0] == "cgo_disposition_v1_d10"
        assert (signals["hold_days"] == 10).all()

    def test_top_n_respected(self, mock_provider, project_root):
        signals, daily = build_cgo_disposition(
            project_root, "2024-06-01", "2024-10-01", top_n=5, data_provider=mock_provider,
        )
        if not signals.empty:
            assert signals.groupby("signal_date")["stock_code"].nunique().max() <= 5

    def test_empty_panel(self, project_root):
        class EmptyProvider(MarketDataProvider):
            def universe(self, pool, as_of=None):
                return []
            def read(self, dataset_id, request):
                return pd.DataFrame()
            def known_at(self, dataset_ids, dates):
                return pd.Series(dtype=str)

        signals, daily = build_cgo_disposition(
            project_root, "2024-06-01", "2024-10-01", data_provider=EmptyProvider(),
        )
        assert signals.empty
        assert daily.empty

    def test_weights_sum_to_one(self, mock_provider, project_root):
        signals, daily = build_cgo_disposition(
            project_root, "2024-06-01", "2024-10-01", data_provider=mock_provider,
        )
        if not signals.empty:
            sums = signals.groupby("signal_date")["target_weight"].sum()
            assert sums.between(0.99, 1.01).all()

    def test_no_limit_locked_names_selected(self, mock_provider, project_root):
        """A stock priced exactly at up_limit on the signal date must never be selected."""
        baseline, _ = build_cgo_disposition(
            project_root, "2024-06-01", "2024-10-01", data_provider=mock_provider,
        )
        assert not baseline.empty
        target_row = baseline.iloc[0]
        locked_code = str(target_row["stock_code"])
        locked_date = pd.Timestamp(target_row["signal_date"])

        orig_read = mock_provider.read

        def _locked_read(dataset_id: str, request: DataRequest) -> pd.DataFrame:
            df = orig_read(dataset_id, request)
            if dataset_id == "stk_limit" and not df.empty:
                px = orig_read("stock_daily", request)[["stock_code", "trade_date", "close"]]
                merged = df.merge(px, on=["stock_code", "trade_date"], how="left")
                mask = merged["stock_code"].eq(locked_code) & pd.to_datetime(merged["trade_date"]).eq(locked_date)
                merged.loc[mask, "up_limit"] = merged.loc[mask, "close"]
                return merged.drop(columns=["close"])
            return df

        mock_provider.read = _locked_read
        signals, _ = build_cgo_disposition(
            project_root, "2024-06-01", "2024-10-01", data_provider=mock_provider,
        )
        assert not signals.empty
        day_sigs = signals[pd.to_datetime(signals["signal_date"]).eq(locked_date)]
        assert locked_code not in set(day_sigs["stock_code"])


class TestPITCompliance:
    def test_known_at_not_in_future(self, mock_provider, project_root):
        from short_alpha_admission.data.pit import validate_known_at

        signals, _ = build_cgo_disposition(
            project_root, "2024-06-01", "2024-10-01", data_provider=mock_provider,
        )
        if not signals.empty:
            violations = validate_known_at(signals)
            assert violations.empty


class TestRegistryIntegration:
    def test_registry_entries_resolve(self):
        from short_alpha_admission.plugins.registry import resolve_registry

        project_root = Path(__file__).resolve().parent.parent
        specs = resolve_registry(project_root, strategy_ids=["cgo_disposition_v1", "cgo_disposition_v1_d10"])
        assert len(specs) == 2
        by_id = {s.strategy_id: s for s in specs}
        assert by_id["cgo_disposition_v1"].hold_days == 5
        assert by_id["cgo_disposition_v1_d10"].hold_days == 10
        assert all(s.card_path.exists() for s in specs)
