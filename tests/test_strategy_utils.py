from __future__ import annotations

import pandas as pd
import pytest

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission_extensions.strategies.strategy_utils import industry_market_gate


class _GateProvider:
    def __init__(self, closes: list[float], missing_pcr_dates: set[pd.Timestamp] | None = None) -> None:
        self.dates = pd.bdate_range("2026-01-01", periods=len(closes))
        self.closes = closes
        self.missing_pcr_dates = missing_pcr_dates or set()

    def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
        start = pd.Timestamp(request.start) if request.start else self.dates.min()
        end = pd.Timestamp(request.end) if request.end else self.dates.max()
        selected = (self.dates >= start) & (self.dates <= end)
        if dataset_id == "benchmark_csi1000":
            return pd.DataFrame({
                "trade_date": self.dates[selected],
                "close": pd.Series(self.closes, index=self.dates).loc[selected].to_numpy(),
            })
        if dataset_id == "option_pcr":
            frame = pd.DataFrame({
                "trade_date": self.dates,
                "pcr_volume": [1.0 + (index % 7) * 0.02 for index in range(len(self.dates))],
            })
            return frame.loc[
                selected & ~frame["trade_date"].isin(self.missing_pcr_dates)
            ].reset_index(drop=True)
        raise KeyError(dataset_id)


def test_industry_market_gate_opens_on_improving_20d_and_positive_5d_return() -> None:
    # The index remains below its level 20 sessions ago, but a recent rebound
    # makes the 20-day loss smaller while the 5-day return turns positive.
    closes = [100.0] * 10 + [100.0 - index * 2.0 for index in range(10)]
    closes += [82.0, 81.0, 80.0, 79.0, 78.0, 79.0, 80.0, 81.0, 82.0, 83.0]
    market = industry_market_gate(_GateProvider(closes), "2026-01-01", "2026-03-31")
    row = market.iloc[-1]

    assert row.market_ret_20 < 0
    assert row.market_ret_5 > 0
    assert row.market_ret_20_change_5 > 0
    assert bool(row.market_trend_recovery) is True


def test_industry_market_gate_opens_when_index_is_above_ma10() -> None:
    closes = [100.0] * 20 + [90.0, 89.0, 88.0, 87.0, 86.0, 85.0, 84.0, 83.0, 100.0, 101.0]
    market = industry_market_gate(_GateProvider(closes), "2026-01-01", "2026-03-31")
    row = market.iloc[-1]

    assert closes[-1] > row.market_ma_10
    assert bool(row.market_trend_recovery) is True


def test_industry_market_gate_stays_closed_during_unrecovered_decline() -> None:
    closes = [120.0 - index for index in range(30)]
    market = industry_market_gate(_GateProvider(closes), "2026-01-01", "2026-03-31")

    assert bool(market.iloc[-1].market_trend_recovery) is False


def test_industry_market_gate_warms_up_before_requested_start() -> None:
    closes = [100.0 + index * 0.1 for index in range(45)]
    provider = _GateProvider(closes)
    requested_start = provider.dates[30].strftime("%Y-%m-%d")

    market = industry_market_gate(provider, requested_start, provider.dates[-1].strftime("%Y-%m-%d"))

    assert market["trade_date"].min() == provider.dates[30]
    assert market.iloc[0]["market_ret_20"] == pytest.approx(closes[30] / closes[10] - 1)
    assert pd.notna(market.iloc[0]["pcr_z20"])


def test_industry_gate_keeps_historical_pcr_holes_closed_without_blocking_later_dates() -> None:
    closes = [100.0 + index * 0.1 for index in range(60)]
    requested_start = pd.Timestamp("2026-02-16")
    warmup_hole = pd.Timestamp("2026-01-20")
    market = industry_market_gate(
        _GateProvider(closes, {warmup_hole, pd.Timestamp("2026-02-20")}),
        str(requested_start.date()), "2026-03-20",
    )
    assert not market.empty
    hole = market.loc[market["trade_date"].eq(pd.Timestamp("2026-02-20"))].iloc[0]
    assert pd.isna(hole["pcr_z20"])
