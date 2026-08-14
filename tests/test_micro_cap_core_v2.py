"""Tests for micro_cap_core_v2 (the fundamental-screen variant of micro_cap_core.py).

v1 behavior is already covered by test_micro_cap_core.py; these tests
focus on what v2 adds: the roe_waa/ocf_to_profit screen and its
fail-closed-on-missing-data behavior.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission_extensions.strategies.micro_cap_core import (
    STRATEGY_VERSION_V2,
    build_micro_cap_core,
    build_micro_cap_core_v2,
)

N_STOCKS = 40
N_DAYS = 420


@pytest.fixture
def synthetic_panel() -> pd.DataFrame:
    np.random.seed(31)
    stocks = [f"stock_{i:04d}" for i in range(N_STOCKS)]
    base_prices = np.cumprod(1 + np.random.randn(N_DAYS, N_STOCKS) * 0.015, axis=0)
    base_prices = base_prices * (5 + np.arange(N_STOCKS) * 0.3)
    base_prices[base_prices < 1.0] = 1.0
    circ_mv = 1e8 + np.arange(N_STOCKS) * 5e7
    dates = pd.bdate_range("2023-01-02", periods=N_DAYS)
    rows = []
    for si, s in enumerate(stocks):
        # Even-indexed stocks are "profitable" (roe>0, ocf_to_profit>0);
        # odd-indexed are "unprofitable" and must be screened out by v2.
        profitable = si % 2 == 0
        for di, d in enumerate(dates):
            p = base_prices[di, si]
            rows.append({
                "stock_code": s, "trade_date": d,
                "open": p * 0.999, "high": p * 1.02, "low": p * 0.98, "close": p,
                "volume_shares": 2_000_000.0, "amount_cny": max(p * 2_000_000.0, 25_000_000.0),
                "vwap": p * 0.998, "circ_mv_cny": circ_mv[si],
                "roe_waa": 0.10 if profitable else -0.05,
                "ocf_to_profit": 1.0 if profitable else -0.5,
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
                return self._panel[["stock_code", "trade_date", "circ_mv_cny"]].copy()
            if dataset_id == "stk_limit":
                out = self._panel[["stock_code", "trade_date", "close"]].copy()
                out["up_limit"] = out["close"] * 1.1
                out["down_limit"] = out["close"] * 0.9
                return out.drop(columns=["close"])
            if dataset_id == "st_flags_pit":
                flags = self._panel[["stock_code", "trade_date"]].copy()
                flags["is_st_pit"] = False
                return flags
            if dataset_id == "fina_indicator":
                first_date = self._panel["trade_date"].min()
                sub = self._panel[self._panel["trade_date"] == first_date]
                return pd.DataFrame({
                    "stock_code": sub["stock_code"].to_numpy(),
                    "pub_date": [first_date] * len(sub),
                    "stat_date": [first_date] * len(sub),
                    "roe_waa": sub["roe_waa"].to_numpy(),
                    "ocf_to_profit": sub["ocf_to_profit"].to_numpy(),
                })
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


class TestBuildMicroCapCoreV2:
    def test_default_build(self, mock_provider, project_root):
        signals, daily = build_micro_cap_core_v2(
            project_root, "2023-10-01", "2023-12-15", data_provider=mock_provider,
        )
        assert not signals.empty
        assert daily["strategy_id"].iloc[0] == "micro_cap_core_v2"
        assert daily["strategy_version"].iloc[0] == STRATEGY_VERSION_V2

    def test_only_profitable_stocks_selected(self, mock_provider, project_root):
        """Every odd-indexed (unprofitable) stock must be screened out."""
        signals, daily = build_micro_cap_core_v2(
            project_root, "2023-10-01", "2023-12-15", top_n=40, data_provider=mock_provider,
        )
        assert not signals.empty
        indices = signals["stock_code"].str.extract(r"(\d+)")[0].astype(int)
        assert (indices % 2 == 0).all()

    def test_v1_still_includes_unprofitable_stocks(self, mock_provider, project_root):
        """v1 has no fundamental screen -- selection should not be
        restricted to even indices the way v2 is."""
        signals, daily = build_micro_cap_core(
            project_root, "2023-10-01", "2023-12-15", top_n=40, data_provider=mock_provider,
        )
        assert not signals.empty
        indices = signals["stock_code"].str.extract(r"(\d+)")[0].astype(int)
        assert (indices % 2 == 1).any()

    def test_v2_selects_fewer_or_equal_names_than_v1(self, mock_provider, project_root):
        signals_v1, _ = build_micro_cap_core(
            project_root, "2023-10-01", "2023-12-15", top_n=75, data_provider=mock_provider,
        )
        signals_v2, _ = build_micro_cap_core_v2(
            project_root, "2023-10-01", "2023-12-15", top_n=75, data_provider=mock_provider,
        )
        v1_max = signals_v1.groupby("signal_date")["stock_code"].nunique().max()
        v2_max = signals_v2.groupby("signal_date")["stock_code"].nunique().max()
        assert v2_max <= v1_max

    def test_missing_fundamental_data_excludes_not_includes(self, synthetic_panel, project_root):
        """Fail-closed: a stock with NO fina_indicator coverage at all must
        be excluded from v2, not silently passed through."""
        class NoFinaProvider(MarketDataProvider):
            def __init__(self, panel):
                self._panel = panel
            def universe(self, pool, as_of=None):
                return list(self._panel["stock_code"].unique())
            def read(self, dataset_id, request):
                if dataset_id == "stock_daily":
                    cols = ["stock_code", "trade_date", "open", "high", "low", "close",
                            "volume_shares", "amount_cny", "vwap"]
                    return self._panel[cols].copy()
                if dataset_id == "daily_basic":
                    return self._panel[["stock_code", "trade_date", "circ_mv_cny"]].copy()
                if dataset_id == "fina_indicator":
                    return pd.DataFrame(columns=["stock_code", "pub_date", "stat_date", "roe_waa", "ocf_to_profit"])
                if dataset_id == "stk_limit":
                    out = self._panel[["stock_code", "trade_date", "close"]].copy()
                    out["up_limit"] = out["close"] * 1.1
                    out["down_limit"] = out["close"] * 0.9
                    return out.drop(columns=["close"])
                if dataset_id == "st_flags_pit":
                    flags = self._panel[["stock_code", "trade_date"]].copy()
                    flags["is_st_pit"] = False
                    return flags
                return pd.DataFrame()
            def known_at(self, dataset_ids, dates):
                return pd.Series(dtype=str) if dates.empty else pd.Series(
                    pd.to_datetime(dates).map(lambda d: f"{d.date()}T18:00:00+08:00"),
                    index=dates.index,
                )

        with pytest.raises(ValueError, match="fina_indicator is required"):
            build_micro_cap_core_v2(
                project_root,
                "2023-10-01",
                "2023-12-15",
                data_provider=NoFinaProvider(synthetic_panel),
            )

    def test_empty_panel(self, project_root):
        class EmptyProvider(MarketDataProvider):
            def universe(self, pool, as_of=None):
                return []
            def read(self, dataset_id, request):
                return pd.DataFrame()
            def known_at(self, dataset_ids, dates):
                return pd.Series(dtype=str)

        signals, daily = build_micro_cap_core_v2(
            project_root, "2023-10-01", "2023-12-15", data_provider=EmptyProvider(),
        )
        assert signals.empty
        assert daily.empty


class TestPITCompliance:
    def test_known_at_not_in_future(self, mock_provider, project_root):
        from short_alpha_admission.data.pit import validate_known_at

        signals, _ = build_micro_cap_core_v2(
            project_root, "2023-10-01", "2023-12-15", data_provider=mock_provider,
        )
        if not signals.empty:
            violations = validate_known_at(signals)
            assert violations.empty


class TestRegistryIntegration:
    def test_registry_entry_resolves(self):
        from short_alpha_admission.plugins.registry import resolve_registry

        project_root = Path(__file__).resolve().parent.parent
        specs = resolve_registry(project_root, strategy_ids=["micro_cap_core_v2"])
        assert len(specs) == 1
        assert specs[0].hold_days == 5
        assert specs[0].card_path.exists()
