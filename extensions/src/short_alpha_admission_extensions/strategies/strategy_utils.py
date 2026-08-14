"""Shared strategy-level scheduling and market-gate primitives."""
from __future__ import annotations

import numpy as np
import pandas as pd

from short_alpha_admission.data import require_unique
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider


def weekly_rebalance_mask(trade_dates: pd.Series) -> pd.Series:
    dates = pd.to_datetime(trade_dates)
    iso = dates.dt.isocalendar()
    week_key = iso["year"].astype(str) + "-W" + iso["week"].astype(str)
    frame = pd.DataFrame({"trade_date": dates, "week_key": week_key})
    first_per_week = frame.groupby("week_key")["trade_date"].transform("min")
    return frame["trade_date"].eq(first_per_week)


def calendar_lookback_date(start: str, calendar_days: int) -> str:
    """Return an ISO date exactly ``calendar_days`` before ``start``."""
    return (pd.Timestamp(start) - pd.Timedelta(days=calendar_days)).strftime("%Y-%m-%d")


def industry_market_gate(
    data_provider: MarketDataProvider, start: str, end: str | None,
) -> pd.DataFrame:
    requested_start = pd.Timestamp(start)
    request = DataRequest.build(start=calendar_lookback_date(start, 90), end=end)
    benchmark = data_provider.read("benchmark_csi1000", request)
    pcr = data_provider.read("option_pcr", request)
    if benchmark.empty:
        raise RuntimeError("industry market gate requires benchmark_csi1000")
    if pcr.empty:
        raise RuntimeError("industry market gate requires option_pcr")
    require_unique(benchmark, ["trade_date"], "benchmark_csi1000")
    require_unique(pcr, ["trade_date"], "option_pcr")
    benchmark = benchmark.sort_values("trade_date").copy()
    pcr = pcr.sort_values("trade_date").copy()
    benchmark["market_ret_20"] = benchmark["close"].pct_change(20)
    benchmark["market_ret_5"] = benchmark["close"].pct_change(5)
    benchmark["market_ma_10"] = benchmark["close"].rolling(10, min_periods=10).mean()
    benchmark["market_ret_20_change_5"] = (
        benchmark["market_ret_20"] - benchmark["market_ret_20"].shift(5)
    )
    benchmark["market_trend_recovery"] = (
        (
            benchmark["market_ret_20_change_5"].gt(0)
            & benchmark["market_ret_5"].gt(0)
        )
        | benchmark["close"].gt(benchmark["market_ma_10"])
    )
    rolling_mean = pcr["pcr_volume"].rolling(20, min_periods=10).mean()
    rolling_std = pcr["pcr_volume"].rolling(20, min_periods=10).std(ddof=0)
    pcr["pcr_z20"] = (pcr["pcr_volume"] - rolling_mean) / rolling_std.replace(0, np.nan)
    market = benchmark[[
        "trade_date", "market_ret_20", "market_ret_5", "market_ma_10",
        "market_ret_20_change_5", "market_trend_recovery",
    ]].merge(
        pcr[["trade_date", "pcr_z20"]], on="trade_date", how="left", validate="one_to_one",
    )
    requested = market.loc[market["trade_date"].ge(requested_start)].copy()
    # A missing/constant PCR window has no evidence to open the gate. Current
    # signal-date availability is enforced separately by source_health, while
    # historical holes remain closed rather than invalidating later sessions.
    requested["market_trend_recovery"] = requested["market_trend_recovery"].fillna(False)
    return requested.reset_index(drop=True)


__all__ = ["calendar_lookback_date", "industry_market_gate", "weekly_rebalance_mask"]
