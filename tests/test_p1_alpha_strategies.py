from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.data.pit import validate_known_at
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission_extensions.strategies.quality_cashflow_lowvol import (
    build_quality_cashflow_lowvol,
)
from short_alpha_admission_extensions.strategies.regime_continuous_allocation import (
    build_regime_continuous_allocation,
    compute_continuous_exposure,
)
from short_alpha_admission_extensions.strategies.strategy_utils import (
    biweekly_rebalance_mask,
    select_with_rank_buffer,
)
from short_alpha_admission_extensions.strategies.true_sue import (
    build_true_sue,
    compute_pit_quarterly_sue,
)


def test_select_with_rank_buffer_reduces_churn_causally() -> None:
    d1, d2 = pd.Timestamp("2026-03-02"), pd.Timestamp("2026-03-03")
    panel = pd.DataFrame([
        # Day 1: a(10), b(9), c(8), d(7) -> top_n=2 picks a, b
        {"trade_date": d1, "stock_code": "a", "score": 10.0},
        {"trade_date": d1, "stock_code": "b", "score": 9.0},
        {"trade_date": d1, "stock_code": "c", "score": 8.0},
        {"trade_date": d1, "stock_code": "d", "score": 7.0},
        # Day 2: c(10), a(9), b(8), d(7) -> with exit_rank=3, b (rank 3) stays held!
        {"trade_date": d2, "stock_code": "c", "score": 10.0},
        {"trade_date": d2, "stock_code": "a", "score": 9.0},
        {"trade_date": d2, "stock_code": "b", "score": 8.0},
        {"trade_date": d2, "stock_code": "d", "score": 7.0},
    ])
    selected = select_with_rank_buffer(panel, top_n=2, exit_rank=3)
    d2_codes = set(selected.loc[selected["trade_date"] == d2, "stock_code"])
    assert d2_codes == {"a", "b"}  # b retained by buffer instead of churning to c

    # With tight exit_rank=2, b (rank 3) exits and c enters
    tight = select_with_rank_buffer(panel, top_n=2, exit_rank=2)
    d2_tight = set(tight.loc[tight["trade_date"] == d2, "stock_code"])
    assert d2_tight == {"a", "c"}


def test_biweekly_rebalance_mask_picks_even_iso_weeks() -> None:
    dates = pd.Series(pd.bdate_range("2026-01-05", periods=25))
    mask = biweekly_rebalance_mask(dates)
    picked = dates[mask]
    assert len(picked) >= 2
    assert (picked.dt.isocalendar().week.astype(int) % 2 == 0).all()


def test_compute_pit_quarterly_sue_decomposes_ytd_eps() -> None:
    # Single stock with 2024 Q1..Q4 and 2025 Q1..Q2 YTD EPS
    # 2024 standalone Q1=0.20, Q2=0.30 (YTD=0.50); 2025 standalone Q1=0.35, Q2=0.55 (YTD=0.90)
    fina = pd.DataFrame([
        {"stock_code": "sh.600001", "stat_date": "2024-03-31", "pub_date": "2024-04-28", "eps": 0.20, "ocf_to_profit": 1.1},
        {"stock_code": "sh.600001", "stat_date": "2024-06-30", "pub_date": "2024-08-25", "eps": 0.50, "ocf_to_profit": 1.1},
        {"stock_code": "sh.600001", "stat_date": "2025-03-31", "pub_date": "2025-04-28", "eps": 0.35, "ocf_to_profit": 1.2},
        {"stock_code": "sh.600001", "stat_date": "2025-06-30", "pub_date": "2025-08-25", "eps": 0.90, "ocf_to_profit": 1.3},
    ])
    out = compute_pit_quarterly_sue(fina)
    q2_2025 = out.loc[out["stat_date"] == pd.Timestamp("2025-06-30")].iloc[0]
    assert np.isclose(q2_2025["q_eps"], 0.55)
    # YoY surprise = 0.55 - 0.30 = 0.25; scale = max(0, |0.30|, 0.05) = 0.30 -> SUE = 0.25 / 0.30
    assert np.isclose(q2_2025["sue_raw"], 0.25 / 0.30, atol=1e-6)


def _mock_provider_for_p1() -> MarketDataProvider:
    rng = np.random.default_rng(123)
    dates = pd.bdate_range("2025-06-02", periods=160)
    stocks = [f"sh.6000{i:02d}" for i in range(15)]
    daily_rows, basic_rows, fina_rows = [], [], []
    for idx, code in enumerate(stocks):
        # Smooth upward drift for low-idx stocks, volatile for high-idx
        vol = 0.008 + idx * 0.002
        prices = 10.0 * np.cumprod(1.0 + rng.normal(0.0005, vol, len(dates)))
        for dt, px in zip(dates, prices):
            daily_rows.append({
                "stock_code": code, "trade_date": dt,
                "open": px * 0.999, "high": px * 1.01, "low": px * 0.99, "close": px,
                "volume_shares": 3_000_000.0, "amount_cny": max(px * 3_000_000.0, 25_000_000.0),
                "vwap": px,
            })
            basic_rows.append({
                "stock_code": code, "trade_date": dt,
                "pb": 1.2 + idx * 0.3,
                "turnover_rate_f_pct": 2.0 + (idx % 3) * 0.5,
            })
        # 2 fiscal years of quarterly EPS: low-idx stocks have strong positive surprise + high cash quality
        base_q = 0.20
        growth = 0.25 if idx < 5 else -0.05
        for yr in (2024, 2025):
            ytd = 0.0
            for q_idx, (mmdd, pub_mmdd) in enumerate([
                ("03-31", "04-28"), ("06-30", "08-25"), ("09-30", "10-28"), ("12-31", "04-20"),
            ]):
                q_eps = base_q * (1.0 + (growth if yr == 2025 else 0.0))
                ytd += q_eps
                pub_yr = yr + 1 if mmdd == "12-31" else yr
                fina_rows.append({
                    "stock_code": code,
                    "stat_date": pd.Timestamp(f"{yr}-{mmdd}"),
                    "pub_date": pd.Timestamp(f"{pub_yr}-{pub_mmdd}"),
                    "eps": ytd,
                    "dt_eps": ytd,
                    "roe_waa": 14.0 - idx * 0.6,
                    "roa": 8.0 - idx * 0.4,
                    "ocf_to_profit": 1.3 if idx < 10 else -0.5,
                    "ocfps": 1.5 - idx * 0.08,
                    "debt_to_assets": 25.0 + idx * 3.0,
                    "netprofit_yoy": 30.0 if idx < 5 else -10.0,
                    "dt_netprofit_yoy": 28.0 if idx < 5 else -12.0,
                })

    daily_df = pd.DataFrame(daily_rows)
    basic_df = pd.DataFrame(basic_rows)
    fina_df = pd.DataFrame(fina_rows)
    bm_ret = pd.Series(0.001, index=dates)
    bm_close = 5000.0 * (1.0 + bm_ret).cumprod()
    bm_df = pd.DataFrame({"trade_date": dates, "close": bm_close.to_numpy(), "daily_return": bm_ret.to_numpy()})

    class MockP1Provider(MarketDataProvider):
        def universe(self, pool: str, as_of: str | None = None) -> list[str]:
            return list(stocks)

        def read(self, dataset_id: str, request) -> pd.DataFrame:
            if dataset_id == "stock_daily":
                return daily_df.copy()
            if dataset_id == "daily_basic":
                return basic_df.copy()
            if dataset_id == "fina_indicator":
                return fina_df.copy()
            if dataset_id == "benchmark_csi1000":
                return bm_df.copy()
            return pd.DataFrame()

        def known_at(self, dataset_ids: list[str], ds: pd.Series) -> pd.Series:
            return pd.Series(pd.to_datetime(ds).map(lambda d: f"{d.date()}T18:00:00+08:00"), index=ds.index)

    return MockP1Provider()


def test_true_sue_and_quality_cashflow_and_continuous_regime_end_to_end(tmp_path: Path) -> None:
    provider = _mock_provider_for_p1()

    sig_sue, daily_sue = build_true_sue(tmp_path, "2025-11-03", "2026-01-10", top_n=5, exit_rank=8, data_provider=provider)
    assert not sig_sue.empty
    assert daily_sue["strategy_id"].iloc[0] == "true_sue_v1"
    # High-surprise stocks (sh.600000..04) must dominate selection
    assert sig_sue["stock_code"].isin([f"sh.60000{i}" for i in range(5)]).mean() >= 0.8
    assert validate_known_at(sig_sue).empty

    sig_q, daily_q = build_quality_cashflow_lowvol(
        tmp_path, "2025-11-03", "2026-01-10", top_n=5, exit_rank=8, data_provider=provider,
    )
    assert not sig_q.empty
    assert daily_q["strategy_id"].iloc[0] == "quality_cashflow_lowvol_v1"
    # Negative ocf_to_profit stocks (idx 10..14) must be excluded fail-closed
    assert not sig_q["stock_code"].isin([f"sh.6000{i:02d}" for i in range(10, 15)]).any()
    assert validate_known_at(sig_q).empty

    sig_rc, daily_rc = build_regime_continuous_allocation(
        tmp_path, "2025-11-03", "2026-01-10", top_n=5, exit_rank=8, data_provider=provider,
    )
    assert not sig_rc.empty
    assert daily_rc["strategy_id"].iloc[0] == "regime_continuous_allocation_v1"
    daily_w = sig_rc.groupby("signal_date")["target_weight"].sum()
    assert daily_w.between(0.29, 1.01).all()
    assert validate_known_at(sig_rc).empty


def test_continuous_exposure_is_strictly_t_minus_1_causal() -> None:
    dates = pd.bdate_range("2025-01-02", periods=100)
    bm = pd.DataFrame({
        "trade_date": dates,
        "close": 5000.0 * (1.001 ** np.arange(100)),
        "daily_return": np.full(100, 0.001),
    })
    turn = pd.DataFrame({"trade_date": dates, "turnover": np.full(100, 2.0)})
    breadth = pd.DataFrame({"trade_date": dates, "breadth": np.full(100, 0.60)})

    full = compute_continuous_exposure(bm, turn, breadth)
    # Corrupt future days after index 70; days 0..70 must remain bitwise identical
    bm_shocked = bm.copy()
    bm_shocked.loc[71:, "close"] *= 0.5
    bm_shocked.loc[71:, "daily_return"] = -0.05
    shocked = compute_continuous_exposure(bm_shocked, turn, breadth)
    pd.testing.assert_series_equal(
        full["exposure_scale"].iloc[:71],
        shocked["exposure_scale"].iloc[:71],
    )
