"""Shared synthetic fixtures for batch3 tests (industry / regime families).

Not a test module itself -- imported by the per-strategy test files. The
MockProvider mirrors LocalTushareProvider._date_filter's start/end
truncation so tests behave like production (a lesson from batch2 wave3).
"""
from __future__ import annotations
import numpy as np
import pandas as pd
from short_alpha_admission.market_data.provider import MarketDataProvider

N_STOCKS, N_DAYS, N_INDUSTRIES = 80, 340, 9


def make_panel(seed: int = 1) -> pd.DataFrame:
    np.random.seed(seed)
    stocks = [f"s{i:04d}" for i in range(N_STOCKS)]
    dates = pd.bdate_range("2023-06-01", periods=N_DAYS)
    prices = np.cumprod(1 + np.random.randn(N_DAYS, N_STOCKS) * 0.015, axis=0) * 10.0
    prices[prices < 1.0] = 1.0
    rows = []
    for si, s in enumerate(stocks):
        for di, d in enumerate(dates):
            p = prices[di, si]
            rows.append(dict(stock_code=s, trade_date=d, open=p * 0.999, high=p * 1.02,
                low=p * 0.98, close=p, volume_shares=1e6, amount_cny=p * 1e6, vwap=p * 0.998,
                pct_change=np.random.randn() * 0.5, circ_mv_cny=1e9,
                turnover_rate_f_pct=2 + np.random.rand() * 3,
                netprofit_yoy=np.random.randn() * 0.2, roe_waa=0.1, ocf_to_profit=1.0))
    return pd.DataFrame(rows)


def make_benchmark(seed: int = 2) -> pd.DataFrame:
    np.random.seed(seed)
    dates = pd.bdate_range("2023-06-01", periods=N_DAYS)
    ret = np.random.randn(N_DAYS) * 0.01
    return pd.DataFrame(dict(trade_date=dates, close=5000 * np.cumprod(1 + ret), daily_return=ret))


def industry_map() -> dict:
    return {f"s{i:04d}": f"ind_{i % N_INDUSTRIES}" for i in range(N_STOCKS)}


class Batch3Provider(MarketDataProvider):
    def __init__(self, panel=None, benchmark=None, with_industry=True, with_fina=True):
        self._panel = panel if panel is not None else make_panel()
        self._bm = benchmark if benchmark is not None else make_benchmark()
        self._inds = industry_map()
        self._with_industry = with_industry
        self._with_fina = with_fina

    def universe(self, pool, as_of=None):
        return list(self._panel["stock_code"].unique())

    def read(self, dsid, req):
        f = self._panel
        if req.start:
            f = f[f["trade_date"] >= pd.Timestamp(req.start)]
        if req.end:
            f = f[f["trade_date"] <= pd.Timestamp(req.end)]
        if dsid == "stock_daily":
            return f[["stock_code", "trade_date", "open", "high", "low", "close",
                      "volume_shares", "amount_cny", "vwap", "pct_change"]].copy()
        if dsid == "daily_basic":
            return f[["stock_code", "trade_date", "circ_mv_cny", "turnover_rate_f_pct"]].copy()
        if dsid == "industry_pit":
            if not self._with_industry:
                return pd.DataFrame()
            r = f[["stock_code", "trade_date"]].copy()
            r["industry_l2"] = r["stock_code"].map(self._inds)
            return r
        if dsid == "benchmark_csi1000":
            b = self._bm
            if req.start:
                b = b[b["trade_date"] >= pd.Timestamp(req.start)]
            if req.end:
                b = b[b["trade_date"] <= pd.Timestamp(req.end)]
            return b.copy()
        if dsid == "fina_indicator":
            if not self._with_fina:
                return pd.DataFrame(columns=[
                    "stock_code", "pub_date", "stat_date", "netprofit_yoy",
                    "roe_waa", "ocf_to_profit",
                ])
            first = self._panel["trade_date"].min()
            sub = self._panel[self._panel["trade_date"] == first]
            return pd.DataFrame(dict(stock_code=sub["stock_code"].to_numpy(), pub_date=first, stat_date=first,
                netprofit_yoy=sub["netprofit_yoy"].to_numpy(), roe_waa=sub["roe_waa"].to_numpy(),
                ocf_to_profit=sub["ocf_to_profit"].to_numpy()))
        if dsid == "option_pcr":
            return pd.DataFrame(columns=["trade_date", "pcr_volume"])
        return pd.DataFrame()

    def known_at(self, ds, dates):
        if len(dates) == 0:
            return pd.Series(dtype=str)
        return pd.Series(pd.to_datetime(dates).map(lambda d: f"{d.date()}T18:00:00+08:00"), index=dates.index)


class EmptyProvider(MarketDataProvider):
    def universe(self, pool, as_of=None): return []
    def read(self, dsid, req): return pd.DataFrame()
    def known_at(self, ds, dates): return pd.Series(dtype=str)
