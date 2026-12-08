"""Tests for the PEAD profit-gap strategy (pead_profit_gap.py)."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission_extensions.strategies.pead_profit_gap import (
    STRATEGY_VERSION,
    build_pead_profit_gap,
)

BASE_DAY = "2023-01-02"
GAP_DAY = "2023-01-03"  # also used as the admission-run `start` so the
                         # cyclical rebalance mask always includes it (see
                         # _cyclical_rebalance_mask: the first unique date
                         # >= start is always a rebalance date).


def _stock_rows(code: str, gap: bool) -> list[dict]:
    dates = pd.bdate_range(BASE_DAY, periods=5)
    rows = []
    for d in dates:
        if str(d.date()) == BASE_DAY:
            open_p, close_p = 10.0, 10.2
        elif str(d.date()) == GAP_DAY and gap:
            open_p, close_p = 10.5, 10.8  # min(10.5,10.8)=10.5 > max(10.0,10.2)=10.2
        elif str(d.date()) == GAP_DAY:
            open_p, close_p = 10.2, 10.3  # no gap: overlaps yesterday's range
        else:
            open_p, close_p = 10.3, 10.3
        rows.append({
            "stock_code": code, "trade_date": d,
            "open": open_p, "high": max(open_p, close_p) * 1.01,
            "low": min(open_p, close_p) * 0.99, "close": close_p,
            "volume_shares": 1_000_000, "amount_cny": close_p * 1_000_000, "vwap": close_p,
        })
    return rows


def _make_panel() -> pd.DataFrame:
    rows = []
    rows += _stock_rows("good_gap_high_growth", gap=True)
    rows += _stock_rows("gap_low_growth", gap=True)
    rows += _stock_rows("no_gap_high_growth", gap=False)
    return pd.DataFrame(rows).sort_values(["stock_code", "trade_date"]).reset_index(drop=True)


def _make_fina(codes_growth: dict[str, float]) -> pd.DataFrame:
    rows = []
    for code, yoy in codes_growth.items():
        rows.append({
            "stock_code": code, "pub_date": pd.Timestamp(BASE_DAY),
            "stat_date": pd.Timestamp(BASE_DAY), "netprofit_yoy": yoy,
        })
    return pd.DataFrame(rows)


def _make_industry(codes_industry: dict[str, str]) -> pd.DataFrame:
    dates = pd.bdate_range(BASE_DAY, periods=5)
    rows = []
    for code, industry in codes_industry.items():
        for d in dates:
            rows.append({"stock_code": code, "trade_date": d, "industry_l2": industry})
    return pd.DataFrame(rows)


def _provider_for(panel: pd.DataFrame, fina: pd.DataFrame, industry: pd.DataFrame) -> MarketDataProvider:
    class MockProvider(MarketDataProvider):
        def universe(self, pool, as_of=None):
            return list(panel["stock_code"].unique())

        def read(self, dataset_id, request):
            p = panel
            if request.end is not None:
                p = p[p["trade_date"] <= pd.Timestamp(request.end)]
            if dataset_id == "stock_daily":
                cols = ["stock_code", "trade_date", "open", "high", "low", "close",
                        "volume_shares", "amount_cny", "vwap"]
                return p[cols].copy()
            if dataset_id == "fina_indicator":
                f = fina
                if request.end is not None:
                    f = f[f["pub_date"] <= pd.Timestamp(request.end)]
                return f.copy()
            if dataset_id == "industry_pit":
                i = industry
                if request.end is not None:
                    i = i[i["trade_date"] <= pd.Timestamp(request.end)]
                return i.copy()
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


class TestBuildPeadProfitGap:
    def test_only_gap_and_growth_together_qualify(self, project_root):
        panel = _make_panel()
        fina = _make_fina({
            "good_gap_high_growth": 25.0,   # gap + growth -> eligible
            "gap_low_growth": 10.0,          # gap but growth below threshold -> excluded
            "no_gap_high_growth": 25.0,      # growth but no gap -> excluded
        })
        industry = _make_industry({
            "good_gap_high_growth": "IND_A",
            "gap_low_growth": "IND_A",
            "no_gap_high_growth": "IND_A",
        })
        provider = _provider_for(panel, fina, industry)
        signals, daily = build_pead_profit_gap(
            project_root, GAP_DAY, "2023-01-06", data_provider=provider,
        )
        assert not signals.empty
        assert daily["strategy_id"].iloc[0] == "pead_profit_gap_v1"
        assert daily["strategy_version"].iloc[0] == STRATEGY_VERSION
        assert set(signals["stock_code"].unique()) == {"good_gap_high_growth"}

    def test_industry_top3_restriction_excludes_smallest_group(self, project_root):
        """Four industries, each with one qualifying (gap+growth) name plus
        extra names in the top-3 to differentiate counts -- the smallest
        (count=1) industry must be excluded."""
        rows = []
        fina_growth: dict[str, float] = {}
        industry_map: dict[str, str] = {}
        # 3 names in IND_BIG, 2 in IND_MID, 1 in IND_SMALL -- all gap+growth eligible.
        for i in range(3):
            code = f"big_{i}"
            rows += _stock_rows(code, gap=True)
            fina_growth[code] = 25.0
            industry_map[code] = "IND_BIG"
        for i in range(2):
            code = f"mid_{i}"
            rows += _stock_rows(code, gap=True)
            fina_growth[code] = 25.0
            industry_map[code] = "IND_MID"
        for i in range(1):
            code = f"small_{i}"
            rows += _stock_rows(code, gap=True)
            fina_growth[code] = 25.0
            industry_map[code] = "IND_SMALL"
        # A 4th industry with only 1 qualifying name too, so IND_SMALL and
        # IND_TINY tie at count=1 -- both should lose to IND_BIG/IND_MID
        # deterministically only if top_n=5 forces a cut; to keep the test
        # unambiguous we instead cap top_n at 5 (3+2) so ties for 3rd place
        # aren't part of the assertion.
        for i in range(1):
            code = f"tiny_{i}"
            rows += _stock_rows(code, gap=True)
            fina_growth[code] = 25.0
            industry_map[code] = "IND_TINY"

        panel = pd.DataFrame(rows).sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
        fina = _make_fina(fina_growth)
        industry = _make_industry(industry_map)
        provider = _provider_for(panel, fina, industry)

        signals, _ = build_pead_profit_gap(
            project_root, GAP_DAY, "2023-01-06", top_n=5, data_provider=provider,
        )
        assert not signals.empty
        selected_industries = {industry_map[c] for c in signals["stock_code"].unique()}
        # IND_BIG (3) and IND_MID (2) must both be in the top-3-by-count
        # industries; at most one of IND_SMALL/IND_TINY (both count=1) can
        # also make it into a 3-industry cap, but never both.
        assert "IND_BIG" in selected_industries
        assert "IND_MID" in selected_industries
        assert not {"IND_SMALL", "IND_TINY"}.issubset(selected_industries)

    def test_no_selection_before_gap_day(self, project_root):
        panel = _make_panel()
        fina = _make_fina({"good_gap_high_growth": 25.0})
        industry = _make_industry({"good_gap_high_growth": "IND_A"})
        provider = _provider_for(panel, fina, industry)
        signals, daily = build_pead_profit_gap(
            project_root, BASE_DAY, BASE_DAY, data_provider=provider,
        )
        assert signals.empty
        assert daily.empty

    def test_captures_gap_regardless_of_start_date(self, project_root):
        panel = _make_panel()
        fina = _make_fina({"good_gap_high_growth": 25.0})
        industry = _make_industry({"good_gap_high_growth": "IND_A"})
        provider = _provider_for(panel, fina, industry)
        # Starting one day before GAP_DAY must still emit the signal on GAP_DAY
        signals, _ = build_pead_profit_gap(
            project_root, BASE_DAY, "2023-01-06", data_provider=provider,
        )
        assert not signals.empty
        assert set(signals["stock_code"].unique()) == {"good_gap_high_growth"}
        assert list(pd.to_datetime(signals["signal_date"]).dt.strftime("%Y-%m-%d").unique()) == [GAP_DAY]

    def test_sparse_single_stock_capped_at_one_over_top_n(self, project_root):
        """When only n=1 stock qualifies (top_n=5), target_weight must be capped at 1/5=0.20."""
        panel = _make_panel()
        fina = _make_fina({"good_gap_high_growth": 25.0})
        industry = _make_industry({"good_gap_high_growth": "IND_A"})
        provider = _provider_for(panel, fina, industry)
        signals, _ = build_pead_profit_gap(
            project_root, GAP_DAY, "2023-01-06", top_n=5, data_provider=provider,
        )
        assert len(signals) == 1
        assert signals["target_weight"].iloc[0] == pytest.approx(0.20)
        assert signals["target_weight"].iloc[0] * 0.06 <= 0.015

    def test_weights_sum_to_one_when_full_basket(self, project_root):
        rows = []
        fina_growth: dict[str, float] = {}
        industry_map: dict[str, str] = {}
        for i in range(5):
            code = f"gap_{i}"
            rows += _stock_rows(code, gap=True)
            fina_growth[code] = 25.0 + i
            industry_map[code] = "IND_A"
        panel = pd.DataFrame(rows).sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
        provider = _provider_for(panel, _make_fina(fina_growth), _make_industry(industry_map))
        signals, _ = build_pead_profit_gap(
            project_root, GAP_DAY, "2023-01-06", top_n=5, data_provider=provider,
        )
        assert len(signals) == 5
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

        signals, daily = build_pead_profit_gap(
            project_root, GAP_DAY, "2023-01-06", data_provider=EmptyProvider(),
        )
        assert signals.empty
        assert daily.empty


class TestPITCompliance:
    def test_known_at_not_in_future(self, project_root):
        from short_alpha_admission.data.pit import validate_known_at

        panel = _make_panel()
        fina = _make_fina({"good_gap_high_growth": 25.0})
        industry = _make_industry({"good_gap_high_growth": "IND_A"})
        provider = _provider_for(panel, fina, industry)
        signals, _ = build_pead_profit_gap(
            project_root, GAP_DAY, "2023-01-06", data_provider=provider,
        )
        if not signals.empty:
            violations = validate_known_at(signals)
            assert violations.empty
