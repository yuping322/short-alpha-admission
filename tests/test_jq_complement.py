"""Synthetic tests for the JoinQuant complement sleeves."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.config.card_loader import load_card
from short_alpha_admission.contracts.signals import validate_signals
from short_alpha_admission.data.pit import validate_known_at
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.plugins.configs import run_config
from short_alpha_admission.plugins.registry import build_registry

from short_alpha_admission_extensions.strategies.csi300_low_turnover import build_csi300_low_turnover
from short_alpha_admission_extensions.strategies.jq_more import (
    build_csi300_cash_earnings_yield,
    build_csi300_low_beta,
    build_csi300_low_ivol,
    build_csi300_low_skew,
    build_csi300_mega10,
    build_industry_relative_pb,
)
from short_alpha_admission_extensions.strategies.gross_profitability import build_gross_profitability
from short_alpha_admission_extensions.strategies.hs300_temperature_switch import build_hs300_temperature_switch
from short_alpha_admission_extensions.strategies.industry_session_split import build_industry_session_split
from short_alpha_admission_extensions.strategies.breadth_gated_small_cap import build_breadth_gated_small_cap
from short_alpha_admission_extensions.strategies.jq_complement_common import (
    classify_temperature,
    percent_cutoff,
    trend_score,
    with_industry,
)
from short_alpha_admission_extensions.strategies.size_style_switch import build_size_style_switch


PROJECT = Path(__file__).resolve().parents[1]
LIVE_WEIGHTS = {
    "val_lowvol_liquid_20d_v1": 0.09,
    "sniper_panic_pcr_breadth_v1": 0.07,
    "sue_pead_v1": 0.07,
    "regime_continuous_allocation_v1": 0.07,
    "industry_composite_rotation_v1": 0.06,
    "small_val_lowvol_rev_20d_v1": 0.06,
    "csi500_ind_pv_val_20d_v1": 0.05,
    "pead_profit_gap_v1": 0.05,
    "structure_repair_d15": 0.05,
    "panic_rebound_v1": 0.05,
    "regime_timing_sleeve_v1": 0.04,
    "cgo_disposition_v1_d15": 0.04,
}


class FrameProvider:
    def __init__(self, frames: dict[str, pd.DataFrame], universes: dict[str, list[str]] | None = None):
        self.frames = frames
        self.universes = universes or {}

    def universe(self, pool: str, as_of: str | None = None) -> list[str]:
        del as_of
        if pool in self.universes:
            return list(self.universes[pool])
        return sorted(self.frames["stock_daily"]["stock_code"].astype(str).unique())

    def read(self, dataset: str, request: DataRequest) -> pd.DataFrame:
        frame = self.frames.get(dataset)
        if frame is None or frame.empty:
            return pd.DataFrame()
        out = frame.copy()
        if request.stock_codes and "stock_code" in out.columns:
            out = out.loc[out["stock_code"].astype(str).isin(set(request.stock_codes))]
        if "trade_date" in out.columns:
            dates = pd.to_datetime(out["trade_date"])
            if request.start:
                out = out.loc[dates.ge(pd.Timestamp(request.start))]
                dates = pd.to_datetime(out["trade_date"])
            if request.end:
                out = out.loc[dates.le(pd.Timestamp(request.end))]
        return out.reset_index(drop=True)


def _prices(rows: list[dict]) -> pd.DataFrame:
    frame = pd.DataFrame(rows)
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    return frame


def _industry(prices: pd.DataFrame, mapping: dict[str, str]) -> pd.DataFrame:
    frame = prices[["stock_code", "trade_date"]].drop_duplicates().copy()
    frame["industry_l2"] = frame["stock_code"].map(mapping)
    return frame


def _fina(rows: list[dict]) -> pd.DataFrame:
    frame = pd.DataFrame(rows)
    frame["pub_date"] = pd.to_datetime(frame["pub_date"])
    frame["stat_date"] = pd.to_datetime(frame["stat_date"])
    return frame


def test_percent_cutoff_follows_the_stored_unit() -> None:
    assert percent_cutoff(pd.Series([16.0, 11.0, 8.0]), 15.0) == 15.0
    assert percent_cutoff(pd.Series([0.16, 0.11, 0.08]), 15.0) == 0.15


def test_trend_score_of_a_log_line_is_annualised_slope() -> None:
    slope = 0.001
    score = trend_score(slope * np.arange(89, dtype=float))
    assert np.isclose(score, np.exp(slope * 250.0) - 1.0)
    assert trend_score(-slope * np.arange(89, dtype=float)) < 0


def test_temperature_uses_only_trailing_closes() -> None:
    cold = np.linspace(200.0, 100.0, 220)
    assert classify_temperature(pd.Series(cold)).iloc[-1] == "cold"
    extended = np.concatenate([cold, np.linspace(100.0, 400.0, 40)])
    full = classify_temperature(pd.Series(extended))
    assert full.iloc[219] == "cold"
    assert classify_temperature(pd.Series(extended[:220])).iloc[-1] == "cold"
    hot = np.linspace(100.0, 300.0, 220)
    assert classify_temperature(pd.Series(hot)).iloc[-1] == "hot"
    warm = np.concatenate([
        np.full(160, 100.0),
        np.linspace(100.0, 140.0, 40),
        np.linspace(140.0, 120.0, 20),
    ])
    assert classify_temperature(pd.Series(warm)).iloc[-1] == "warm"


def test_session_split_buys_the_high_intraday_low_overnight_industry() -> None:
    dates = pd.bdate_range("2024-01-02", periods=50)
    specs = [
        ("sh.600000", "ind_0", 0.02, -0.02, 2.0e8),
        ("sh.600001", "ind_0", 0.02, -0.02, 1.0e8),
        ("sh.600010", "ind_1", 0.01, -0.01, 1.0e8),
        ("sh.600020", "ind_2", 0.00, 0.00, 1.0e8),
        ("sh.600030", "ind_3", -0.01, 0.01, 1.0e8),
        ("sh.600040", "ind_4", -0.02, 0.02, 1.0e8),
    ]
    rows = []
    mapping = {}
    for code, industry, intraday, overnight, amount in specs:
        mapping[code] = industry
        open_price = 10.0
        for date in dates:
            close = open_price * (1.0 + intraday)
            rows.append({
                "stock_code": code,
                "trade_date": date,
                "open": open_price,
                "high": max(open_price, close),
                "low": min(open_price, close),
                "close": close,
                "volume_shares": 1_000_000,
                "amount_cny": amount,
                "vwap": (open_price + close) / 2.0,
            })
            open_price = close * (1.0 + overnight)
    prices = _prices(rows)
    provider = FrameProvider({"stock_daily": prices, "industry_pit": _industry(prices, mapping)})
    signals, _daily = build_industry_session_split(
        PROJECT, "2024-01-02", "2024-04-30", data_provider=provider,
    )
    assert not signals.empty
    assert set(signals["stock_code"]) == {"sh.600000", "sh.600001"}
    assert signals["hold_days"].eq(20).all()
    assert signals["entry_model"].eq("next_vwap").all()
    assert validate_known_at(signals).empty
    february = signals.loc[signals["signal_date"].eq(pd.Timestamp("2024-02-01"))]
    assert set(february["stock_code"]) == {"sh.600000", "sh.600001"}
    assert february["target_weight"].sum() == 1.0


def test_spoiler_industry_forces_the_small_cap_sleeve_to_cash() -> None:
    signals = _breadth_signals(leader="银行", stock_num=1)
    assert signals.empty


def test_open_breadth_gate_buys_the_smallest_name_that_clears_profitability() -> None:
    signals = _breadth_signals(leader="食品", stock_num=1)
    assert not signals.empty
    assert set(signals["stock_code"]) == {"sz.000001"}
    assert validate_known_at(signals).empty


def _breadth_signals(leader: str, stock_num: int) -> pd.DataFrame:
    dates = pd.bdate_range("2024-03-01", periods=30)
    rows = []
    mapping = {}
    codes = {
        leader: ["sz.000001", "sz.000002"],
        "医药": ["sz.000011"],
        "电子": ["sz.000021"],
        "家电": ["sz.000031"],
    }
    # The future report belongs to a tiny name that must stay invisible.
    codes["家电"].append("sz.000099")
    for industry, members in codes.items():
        for code in members:
            mapping[code] = industry
            price = 10.0
            for index, date in enumerate(dates):
                step = 1.01 if code == "sz.000002" else 1.0
                close = price * step
                rows.append({
                    "stock_code": code,
                    "trade_date": date,
                    "open": price,
                    "high": close,
                    "low": price,
                    "close": close,
                    "volume_shares": 1_000_000,
                    "amount_cny": 50_000_000,
                    "vwap": close,
                    "circ_mv_cny": {
                        "sz.000001": 2.0e9,
                        "sz.000002": 8.0e9,
                        "sz.000011": 1.0e9,
                        "sz.000021": 6.0e9,
                        "sz.000031": 7.0e9,
                        "sz.000099": 1.0e8,
                    }[code],
                    "pb": 1.0,
                    "pe_ttm": 10.0,
                })
                price = close
                del index
    prices = _prices(rows)
    basics = prices[["stock_code", "trade_date", "circ_mv_cny", "pb", "pe_ttm"]].copy()
    prices = prices.drop(columns=["circ_mv_cny", "pb", "pe_ttm"])
    fina_rows = []
    for code in mapping:
        published = "2024-06-01" if code == "sz.000099" else "2024-01-15"
        roe, roa = (4.0, 2.0) if code == "sz.000011" else (20.0, 12.0)
        fina_rows.append({
            "stock_code": code,
            "pub_date": published,
            "stat_date": "2023-09-30",
            "roe_waa": roe,
            "roa": roa,
            "netprofit_yoy": 10.0,
            "ocf_to_profit": 1.5,
        })
    provider = FrameProvider({
        "stock_daily": prices,
        "daily_basic": basics,
        "industry_pit": _industry(prices, mapping),
        "fina_indicator": _fina(fina_rows),
    })
    signals, _daily = build_breadth_gated_small_cap(
        PROJECT, "2024-03-01", "2024-04-30", data_provider=provider,
        min_listed_sessions=20, stock_num=stock_num,
    )
    return signals


def test_gross_profitability_ignores_unpublished_reports_and_requires_revenue() -> None:
    dates = pd.bdate_range("2024-02-01", periods=5)
    specs = {
        "sz.000001": (10.0, 1.0, 100.0, "食品", 40.0, 100.0, 200.0, "2024-01-15"),
        "sz.000002": (12.0, 1.1, 90.0, "食品", 10.0, 100.0, 200.0, "2024-01-15"),
        "sz.000003": (80.0, 1.0, 110.0, "医药", 90.0, 100.0, 100.0, "2024-01-15"),
        "sz.000004": (10.0, 1.0, 10.0, "医药", 90.0, 100.0, 100.0, "2024-01-15"),
        "sz.000005": (10.0, 1.0, 200.0, "电子", 95.0, 500.0, 100.0, "2024-03-01"),
    }
    price_rows = []
    basic_rows = []
    mapping = {}
    financials = []
    for code, (pe, pb, cap, industry, margin, revenue, assets, published) in specs.items():
        mapping[code] = industry
        for date in dates:
            price_rows.append({
                "stock_code": code, "trade_date": date, "open": 10, "high": 10, "low": 10,
                "close": 10, "volume_shares": 1_000_000, "amount_cny": 1e8, "vwap": 10,
            })
            basic_rows.append({
                "stock_code": code, "trade_date": date, "pe_ttm": pe, "pb": pb,
                "circ_mv_cny": cap * 1e8, "turnover_rate_f_pct": 1.0,
            })
        financials.append({
            "stock_code": code, "pub_date": published, "stat_date": "2023-09-30",
            "gross_margin_pct": margin, "revenue_cny": revenue * 1e8, "total_assets_cny": assets * 1e8,
        })
    prices = _prices(price_rows)
    provider = FrameProvider({
        "stock_daily": prices,
        "daily_basic": _prices(basic_rows),
        "industry_pit": _industry(prices, mapping),
        "rfscore7_financials": _fina(financials),
    })
    signals, _daily = build_gross_profitability(PROJECT, "2024-02-01", "2024-02-29", data_provider=provider)
    assert set(signals["stock_code"]) == {"sz.000001"}
    assert validate_known_at(signals).empty
    broken = dict(provider.frames)
    broken["rfscore7_financials"] = broken["rfscore7_financials"].drop(columns=["revenue_cny"])
    try:
        build_gross_profitability(PROJECT, "2024-02-01", "2024-02-29", data_provider=FrameProvider(broken))
    except ValueError as exc:
        assert "revenue_cny" in str(exc)
    else:
        raise AssertionError("missing revenue must fail the build")


def test_temperature_switch_changes_the_screen_and_does_not_read_future_closes() -> None:
    cold_signals = _temperature_signals(np.linspace(200.0, 80.0, 240), hot=False)
    assert set(cold_signals["stock_code"]) == {"sh.600001"}
    hot_signals = _temperature_signals(np.linspace(80.0, 240.0, 240), hot=True)
    assert set(hot_signals["stock_code"]) == {"sh.600002"}
    assert validate_known_at(hot_signals).empty


def _temperature_signals(path: np.ndarray, hot: bool) -> pd.DataFrame:
    dates = pd.bdate_range("2023-01-03", periods=len(path))
    codes = ["sh.600001", "sh.600002", "sh.600003", "sh.600004"]
    rows = []
    basics = []
    for code in codes:
        price = 10.0
        for date, level in zip(dates, path, strict=True):
            close = float(level) / 10.0
            rows.append({
                "stock_code": code, "trade_date": date, "open": price, "high": max(price, close),
                "low": min(price, close), "close": close, "volume_shares": 1e6, "amount_cny": 1e8,
                "vwap": close,
            })
            basics.append({
                "stock_code": code, "trade_date": date,
                "pb": {"sh.600001": 0.5, "sh.600002": 4.0, "sh.600003": 0.5, "sh.600004": 0.5}[code],
                "circ_mv_cny": 1e11, "turnover_rate_f_pct": 1.0, "pe_ttm": 12.0,
            })
            price = close
            del level
    financials = []
    for code, ocf, yoy in (
        ("sh.600001", 3.0, 8.0),
        ("sh.600002", 1.0, 30.0),
        ("sh.600003", 0.2, 8.0),
        ("sh.600004", 3.0, -5.0),
    ):
        financials.append({
            "stock_code": code, "pub_date": "2022-04-30", "stat_date": "2022-03-31",
            "roa": 12.0, "ocf_to_profit": ocf, "netprofit_yoy": yoy, "roe_waa": 12.0,
        })
    prices = _prices(rows)
    provider = FrameProvider(
        {
            "stock_daily": prices,
            "daily_basic": _prices(basics),
            "fina_indicator": _fina(financials),
        },
        universes={"csi300": codes},
    )
    signals, daily = build_hs300_temperature_switch(
        PROJECT, "2023-01-03", "2024-02-29", data_provider=provider,
    )
    assert not signals.empty
    assert set(daily["temperature"]) == {"hot" if hot else "cold"}
    return signals


def test_size_switch_holds_the_positive_side_and_goes_to_cash_when_both_fall() -> None:
    rising = _size_signals(large_slope=0.01, small_slope=-0.01)
    assert not rising.empty
    assert rising["stock_code"].str.startswith("sh.600").all()
    assert set(rising.groupby("signal_date")["stock_code"].nunique()) == {10}
    best = rising.loc[rising["signal_date"].eq(rising["signal_date"].max()), "stock_code"]
    assert "sh.600019" in set(best)
    assert validate_known_at(rising).empty
    validate_signals(rising)
    assert rising["side"].eq("long").all()
    cash = _size_signals(large_slope=-0.01, small_slope=-0.012)
    assert cash.empty


def _size_signals(large_slope: float, small_slope: float) -> pd.DataFrame:
    dates = pd.bdate_range("2024-01-02", periods=80)
    large = [f"sh.600{index:03d}" for index in range(20)]
    small = [f"sz.000{index:03d}" for index in range(20)]
    rows = []
    basics = []
    financials = []
    for index, code in enumerate(large + small):
        slope = large_slope if code in large else small_slope
        for step, date in enumerate(dates):
            close = float(np.exp(slope * step))
            rows.append({
                "stock_code": code, "trade_date": date, "open": close, "high": close, "low": close,
                "close": close, "volume_shares": 1e6, "amount_cny": 8e7, "vwap": close,
            })
            basics.append({
                "stock_code": code, "trade_date": date,
                "circ_mv_cny": 1e11 if code in large else 1e8,
                "pb": 1.0, "pe_ttm": 10.0, "turnover_rate_f_pct": 2.0,
            })
        financials.append({
            "stock_code": code, "pub_date": "2023-10-31", "stat_date": "2023-09-30",
            "roe_waa": 8.0, "roa": 4.0,
            "netprofit_yoy": float(index + 1) if code in large else 1.0,
            "ocf_to_profit": 1.0,
        })
    prices = _prices(rows)
    provider = FrameProvider(
        {
            "stock_daily": prices,
            "daily_basic": _prices(basics),
            "fina_indicator": _fina(financials),
        },
        universes={"csi300": large},
    )
    signals, _daily = build_size_style_switch(
        PROJECT, "2024-01-02", "2024-05-31", data_provider=provider,
        trend_window=20, min_listed_sessions=5,
    )
    return signals


def _daily_rows(codes: list[str], dates, close_of) -> tuple[pd.DataFrame, pd.DataFrame]:
    prices, basics = [], []
    for code in codes:
        for step, date in enumerate(dates):
            close = float(close_of(code, step))
            prices.append({
                "stock_code": code, "trade_date": date, "open": close, "high": close, "low": close,
                "close": close, "volume_shares": 1_000_000, "amount_cny": 2e8, "vwap": close,
            })
            basics.append({
                "stock_code": code, "trade_date": date, "circ_mv_cny": 1e11,
                "pb": 1.5, "pe_ttm": 10.0, "turnover_rate_f_pct": 1.0,
            })
    return _prices(prices), _prices(basics)


def test_low_beta_prefers_the_flat_non_st_name() -> None:
    dates = pd.bdate_range("2023-08-01", "2024-01-31")
    codes = ["sh.600001", "sh.600002", "sh.600003"]

    def close_of(code, step):
        if code == "sh.600002":
            return 10.0 * np.exp(0.002 * step)
        return 10.0

    prices, basics = _daily_rows(codes, dates, close_of)
    provider = FrameProvider(
        {
            "stock_daily": prices,
            "daily_basic": basics,
            "stock_basic": pd.DataFrame({
                "stock_code": codes,
                "is_st_static": [False, False, True],
            }),
        },
        universes={"csi300": codes},
    )
    signals, _daily = build_csi300_low_beta(
        PROJECT, "2024-01-02", "2024-01-31", data_provider=provider, top_n=1, min_names=1,
    )
    assert set(signals["stock_code"]) == {"sh.600001"}
    assert validate_known_at(signals).empty


def test_low_ivol_prefers_the_smoother_name() -> None:
    dates = pd.bdate_range("2023-08-01", "2024-01-31")
    codes = ["sh.600001", "sh.600002"]

    def close_of(code, step):
        trend = 10.0 * np.exp(0.001 * step)
        if code == "sh.600002" and step % 2 == 0:
            return trend * 1.08
        if code == "sh.600002":
            return trend * 0.92
        return trend

    prices, basics = _daily_rows(codes, dates, close_of)
    provider = FrameProvider(
        {"stock_daily": prices, "daily_basic": basics},
        universes={"csi300": codes},
    )
    signals, _daily = build_csi300_low_ivol(
        PROJECT, "2024-01-02", "2024-01-31", data_provider=provider, top_n=1, min_names=1,
    )
    assert set(signals["stock_code"]) == {"sh.600001"}


def test_low_skew_prefers_the_left_tail() -> None:
    dates = pd.bdate_range("2023-08-01", "2024-01-31")
    codes = ["sh.600001", "sh.600002"]

    signal_step = int(np.argmax(dates >= pd.Timestamp("2024-01-02")))

    def close_of(code, step):
        if code == "sh.600001" and step >= signal_step - 10:
            return 8.0
        if code == "sh.600002" and step >= signal_step - 10:
            return 15.0
        return 10.0

    prices, basics = _daily_rows(codes, dates, close_of)
    provider = FrameProvider(
        {"stock_daily": prices, "daily_basic": basics},
        universes={"csi300": codes},
    )
    signals, _daily = build_csi300_low_skew(
        PROJECT, "2024-01-02", "2024-01-31", data_provider=provider, top_n=1, min_names=1,
    )
    assert set(signals["stock_code"]) == {"sh.600001"}


def test_mega10_buys_the_largest_index_weight() -> None:
    dates = pd.bdate_range("2024-01-02", "2024-01-08")
    prices, basics = _daily_rows(["sh.600001", "sh.600002"], dates, lambda _code, _step: 10.0)
    weights = pd.DataFrame({
        "snapshot_date": pd.to_datetime(["2023-12-29", "2023-12-29"]),
        "stock_code": ["sh.600001", "sh.600002"],
        "weight": [1.0, 9.0],
    })
    provider = FrameProvider(
        {"stock_daily": prices, "daily_basic": basics, "universe_csi300_pit": weights},
        universes={"csi300": ["sh.600001", "sh.600002"]},
    )
    signals, _daily = build_csi300_mega10(
        PROJECT, "2024-01-02", "2024-01-08", data_provider=provider, top_n=1, min_names=1,
    )
    assert set(signals["stock_code"]) == {"sh.600002"}


def test_relative_pb_buys_the_cheap_name_inside_its_industry() -> None:
    dates = pd.bdate_range("2024-02-01", "2024-02-05")
    specs = {
        "sh.600001": (1.0, "银行"),
        "sh.600002": (3.0, "银行"),
        "sh.600003": (2.0, "食品"),
        "sh.600004": (2.0, "食品"),
    }
    prices, basics = [], []
    for code, (pb, _name) in specs.items():
        for date in dates:
            prices.append({
                "stock_code": code, "trade_date": date, "open": 10, "high": 10, "low": 10,
                "close": 10, "volume_shares": 1e6, "amount_cny": 2e8, "vwap": 10,
            })
            basics.append({
                "stock_code": code, "trade_date": date, "circ_mv_cny": 1e11,
                "pb": pb, "pe_ttm": 10.0, "turnover_rate_f_pct": 1.0,
            })
    price_frame = _prices(prices)
    industry = _industry(price_frame, {code: spec[1] for code, spec in specs.items()})
    provider = FrameProvider({
        "stock_daily": price_frame,
        "daily_basic": _prices(basics),
        "industry_pit": industry,
    })
    signals, _daily = build_industry_relative_pb(
        PROJECT, "2024-02-01", "2024-02-05", data_provider=provider,
        top_n=1, min_names=1, per_industry=1,
    )
    assert set(signals["stock_code"]) == {"sh.600001"}


def test_cash_yield_buys_the_higher_cash_ratio() -> None:
    dates = pd.bdate_range("2024-03-01", "2024-03-05")
    prices, basics = _daily_rows(
        ["sh.600001", "sh.600002"], dates, lambda _code, _step: 10.0,
    )
    basics.loc[basics["stock_code"].eq("sh.600001"), "pe_ttm"] = 8.0
    basics.loc[basics["stock_code"].eq("sh.600002"), "pe_ttm"] = 20.0
    fina = _fina([
        {"stock_code": "sh.600001", "pub_date": "2024-01-31", "stat_date": "2023-12-31",
         "roe_waa": 12.0, "ocf_to_profit": 1.2, "netprofit_yoy": 8.0},
        {"stock_code": "sh.600002", "pub_date": "2024-01-31", "stat_date": "2023-12-31",
         "roe_waa": 12.0, "ocf_to_profit": 0.2, "netprofit_yoy": 8.0},
    ])
    provider = FrameProvider(
        {"stock_daily": prices, "daily_basic": basics, "fina_indicator": fina},
        universes={"csi300": ["sh.600001", "sh.600002"]},
    )
    signals, _daily = build_csi300_cash_earnings_yield(
        PROJECT, "2024-03-01", "2024-03-05", data_provider=provider, top_n=1, min_names=1,
    )
    assert set(signals["stock_code"]) == {"sh.600001"}


def test_low_turnover_keeps_the_quiet_liquid_name() -> None:
    dates = pd.bdate_range("2024-01-02", "2024-02-02")
    specs = {
        "sh.600001": (0.2, 2e8, False),
        "sh.600002": (4.0, 2e8, False),
        "sh.600003": (0.05, 1e6, False),
        "sh.600004": (0.1, 2e8, True),
        "sh.600005": (1.0, 2e8, False),
    }
    prices = []
    basics = []
    for code, (turnover, amount, _st) in specs.items():
        for date in dates:
            prices.append({
                "stock_code": code, "trade_date": date, "open": 10, "high": 10, "low": 10,
                "close": 10, "volume_shares": 1_000_000, "amount_cny": amount, "vwap": 10,
            })
            basics.append({
                "stock_code": code, "trade_date": date, "turnover_rate_f_pct": turnover,
                "circ_mv_cny": 1e11, "pb": 1.5, "pe_ttm": 10.0,
            })
    price_frame = _prices(prices)
    basic_frame = pd.DataFrame({
        "stock_code": list(specs),
        "is_st_static": [specs[code][2] for code in specs],
    })
    provider = FrameProvider(
        {
            "stock_daily": price_frame,
            "daily_basic": _prices(basics),
            "stock_basic": basic_frame,
        },
        universes={"csi300": list(specs)},
    )
    signals, _daily = build_csi300_low_turnover(
        PROJECT, "2024-02-01", "2024-02-05", data_provider=provider,
        top_n=1, turnover_window=5, amount_window=5, min_names=1,
    )
    assert set(signals["stock_code"]) == {"sh.600001"}
    assert validate_known_at(signals).empty


def test_with_industry_drops_names_shenwan_never_classified() -> None:
    prices = _prices([
        {"trade_date": "2024-01-02", "stock_code": "sh.600000", "close": 10.0},
        {"trade_date": "2024-01-02", "stock_code": "bj.920000", "close": 4.0},
    ])
    industry = pd.DataFrame({
        "stock_code": ["sh.600000"],
        "trade_date": pd.to_datetime(["2024-01-02"]),
        "industry_l2": ["银行"],
    })
    provider = FrameProvider({"industry_pit": industry})
    attached = with_industry(prices, provider, DataRequest.build(start="2024-01-02", end="2024-01-02"))
    assert list(attached["stock_code"]) == ["sh.600000"]
    assert attached["industry_l2"].iloc[0] == "银行"


def test_complement_preset_is_zero_weight_and_live_book_is_unchanged() -> None:
    registry = build_registry(PROJECT)
    expected = {
        "industry_session_split_v1": 20,
        "breadth_gated_small_cap_v1": 5,
        "gross_profitability_v1": 20,
        "hs300_temperature_switch_v1": 20,
        "size_style_switch_v1": 5,
        "csi300_low_turnover_v1": 20,
        "csi300_low_beta_v1": 20,
        "csi300_low_ivol_v1": 20,
        "csi300_industry_relative_reversal_20d_v1": 20,
        "csi300_industry_relative_reversal_60d_v1": 20,
        "csi300_mega10_v1": 20,
        "csi300_cash_earnings_yield_v1": 20,
        "cash_earnings_yield_v1": 20,
        "csi300_low_skew_v1": 20,
        "industry_relative_pb_v1": 20,
        "piotroski_like_v1": 20,
    }
    for strategy_id, hold_days in expected.items():
        spec = registry[strategy_id]
        card = load_card(spec.card_path)
        assert spec.default_weight == 0.0
        assert spec.hold_days == hold_days
        assert spec.entry_model == "next_vwap"
        assert spec.role == "Window"
        assert card.strategy_id == strategy_id
        assert card.hold_days == hold_days
        assert card.entry_model == "next_vwap"
        assert card.role == "Window"
        assert spec.metadata["evaluation_mode"] == "factor_research"
    live = run_config("live_low_turnover_v1", project_root=PROJECT)
    weights = {item.strategy_id: item.allocation for item in live.allocations}
    for strategy_id, weight in LIVE_WEIGHTS.items():
        assert weights[strategy_id] == weight
    assert abs(sum(weights.values()) - 0.70) < 1e-12
    complement = run_config("jq_complement_v1", project_root=PROJECT)
    assert complement.start == "2024-03-01"
    assert complement.mode == "paper_replay"
    assert {item.strategy_id for item in complement.allocations} == set(expected)
    assert all(item.allocation == 0.0 and item.enabled for item in complement.allocations)
    assert complement.primary.one_way_cost == 0.0015
    assert complement.primary.entry_model == "next_vwap"
