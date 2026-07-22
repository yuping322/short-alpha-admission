"""Tests for the ST-risk eligibility filter helper (st_risk_filter.py)."""

from __future__ import annotations

import pandas as pd
import pytest

from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission.strategies.st_risk_filter import chronic_loss_risk_mask


class _FakeRequest:
    """Minimal stand-in -- chronic_loss_risk_mask only forwards this to
    data_provider.read, it never inspects it directly."""


def _provider(fina: pd.DataFrame) -> MarketDataProvider:
    class Provider(MarketDataProvider):
        def universe(self, pool, as_of=None):
            return []
        def read(self, dataset_id, request):
            if dataset_id == "fina_indicator":
                return fina.copy()
            return pd.DataFrame()
        def known_at(self, dataset_ids, dates):
            return pd.Series(dtype=str)
    return Provider()


class TestChronicLossRiskMask:
    def test_three_consecutive_loss_years_flags_from_third_pub_date(self):
        fina = pd.DataFrame([
            {"stock_code": "chronic_loser", "stat_date": "2020-12-31", "pub_date": "2021-03-01", "roe_waa": -0.05},
            {"stock_code": "chronic_loser", "stat_date": "2021-12-31", "pub_date": "2022-03-01", "roe_waa": -0.08},
            {"stock_code": "chronic_loser", "stat_date": "2022-12-31", "pub_date": "2023-03-01", "roe_waa": -0.02},
        ])
        panel = pd.DataFrame({
            "stock_code": ["chronic_loser"] * 4,
            "trade_date": pd.to_datetime(["2022-06-01", "2023-01-01", "2023-03-01", "2023-06-01"]),
        })
        result = chronic_loss_risk_mask(panel, _provider(fina), _FakeRequest())
        # Before the third loss year's publication: not flagged.
        assert result.iloc[0] == False
        assert result.iloc[1] == False
        # On and after the third loss year's publication date: flagged.
        assert result.iloc[2] == True
        assert result.iloc[3] == True

    def test_streak_broken_by_a_profitable_year_never_flags(self):
        fina = pd.DataFrame([
            {"stock_code": "recovered", "stat_date": "2020-12-31", "pub_date": "2021-03-01", "roe_waa": -0.05},
            {"stock_code": "recovered", "stat_date": "2021-12-31", "pub_date": "2022-03-01", "roe_waa": 0.03},
            {"stock_code": "recovered", "stat_date": "2022-12-31", "pub_date": "2023-03-01", "roe_waa": -0.02},
        ])
        panel = pd.DataFrame({
            "stock_code": ["recovered"] * 2,
            "trade_date": pd.to_datetime(["2023-04-01", "2023-06-01"]),
        })
        result = chronic_loss_risk_mask(panel, _provider(fina), _FakeRequest())
        assert not result.any()

    def test_insufficient_annual_history_never_flags(self):
        """A stock with fewer than 3 annual rows has insufficient evidence
        of chronic loss -- this filter must not flag it (fail-safe in the
        direction of not-flagged, not fail-closed like most other filters
        in this registry -- see module docstring)."""
        fina = pd.DataFrame([
            {"stock_code": "too_new", "stat_date": "2022-12-31", "pub_date": "2023-03-01", "roe_waa": -0.10},
        ])
        panel = pd.DataFrame({
            "stock_code": ["too_new"] * 2,
            "trade_date": pd.to_datetime(["2023-04-01", "2023-06-01"]),
        })
        result = chronic_loss_risk_mask(panel, _provider(fina), _FakeRequest())
        assert not result.any()

    def test_quarterly_non_annual_rows_are_ignored(self):
        """Only stat_date month==12 (annual) rows count -- interim quarterly
        losses must not trigger the flag on their own."""
        fina = pd.DataFrame([
            {"stock_code": "quarterly_only", "stat_date": "2022-03-31", "pub_date": "2022-04-20", "roe_waa": -0.05},
            {"stock_code": "quarterly_only", "stat_date": "2022-06-30", "pub_date": "2022-07-20", "roe_waa": -0.05},
            {"stock_code": "quarterly_only", "stat_date": "2022-09-30", "pub_date": "2022-10-20", "roe_waa": -0.05},
        ])
        panel = pd.DataFrame({
            "stock_code": ["quarterly_only"],
            "trade_date": pd.to_datetime(["2023-01-01"]),
        })
        result = chronic_loss_risk_mask(panel, _provider(fina), _FakeRequest())
        assert not result.any()

    def test_empty_fina_returns_all_false(self):
        panel = pd.DataFrame({
            "stock_code": ["any"],
            "trade_date": pd.to_datetime(["2023-01-01"]),
        })
        result = chronic_loss_risk_mask(panel, _provider(pd.DataFrame()), _FakeRequest())
        assert not result.any()
        assert len(result) == len(panel)

    def test_multiple_stocks_independent(self):
        fina = pd.DataFrame([
            {"stock_code": "loser", "stat_date": "2020-12-31", "pub_date": "2021-03-01", "roe_waa": -0.05},
            {"stock_code": "loser", "stat_date": "2021-12-31", "pub_date": "2022-03-01", "roe_waa": -0.08},
            {"stock_code": "loser", "stat_date": "2022-12-31", "pub_date": "2023-03-01", "roe_waa": -0.02},
            {"stock_code": "winner", "stat_date": "2020-12-31", "pub_date": "2021-03-01", "roe_waa": 0.10},
            {"stock_code": "winner", "stat_date": "2021-12-31", "pub_date": "2022-03-01", "roe_waa": 0.12},
            {"stock_code": "winner", "stat_date": "2022-12-31", "pub_date": "2023-03-01", "roe_waa": 0.09},
        ])
        panel = pd.DataFrame({
            "stock_code": ["loser", "winner"],
            "trade_date": pd.to_datetime(["2023-06-01", "2023-06-01"]),
        })
        result = chronic_loss_risk_mask(panel, _provider(fina), _FakeRequest())
        by_stock = dict(zip(panel["stock_code"], result))
        assert by_stock["loser"] == True
        assert by_stock["winner"] == False
