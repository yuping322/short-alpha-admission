"""Unit & contract tests for Alpha-Governor v8.0 dual strategies in SAA."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission_extensions.registry import resolve_registry
from short_alpha_admission_extensions.research.cross_asset import CrossMarket, simulate
from short_alpha_admission_extensions.strategies.alpha_governor_fortress_v8 import (
    STRATEGY_ID as FORTRESS_ID,
    build_alpha_governor_fortress_v8,
)
from short_alpha_admission_extensions.strategies.alpha_governor_multiasset_3sleeve_v8 import (
    DEFAULT_BOND_ETFS,
    DEFAULT_GOLD_ETF,
    DEFAULT_OVERSEAS_ETFS,
    STRATEGY_ID as MULTIASSET_ID,
    ThreeSleeveConfig,
    build_alpha_governor_multiasset_3sleeve_v8,
    build_three_sleeve_ma60_targets,
    compute_three_sleeve_weights_frame,
    simulate_three_sleeve_ma60,
)


class _SyntheticProvider:
    """Minimal in-memory MarketDataProvider supporting stock + ETF datasets."""

    def __init__(self, datasets: dict[str, pd.DataFrame]) -> None:
        self._datasets = {k: v.copy() for k, v in datasets.items()}

    def read(self, dataset: str, request: DataRequest | None = None) -> pd.DataFrame:
        df = self._datasets.get(dataset)
        if df is None or df.empty:
            return pd.DataFrame()
        out = df.copy()
        if request is not None:
            if request.stock_codes and "stock_code" in out.columns:
                codes = set(request.stock_codes)
                # Also allow ts_code/baostock alias matching
                expanded = set(codes)
                for c in codes:
                    if "." in c:
                        p1, p2 = c.split(".", 1)
                        if p1.isdigit():
                            expanded.add(f"{p2.lower()}.{p1}")
                        else:
                            expanded.add(f"{p2}.{p1.upper()}")
                out = out.loc[out["stock_code"].astype(str).isin(expanded)]
            if "trade_date" in out.columns:
                dt = pd.to_datetime(out["trade_date"])
                if request.start:
                    out = out.loc[dt >= pd.Timestamp(request.start)]
                if request.end:
                    out = out.loc[dt <= pd.Timestamp(request.end)]
        return out.reset_index(drop=True)


def _make_equity_datasets(
    n_days: int = 160,
    n_stocks: int = 60,
    *,
    mutate_after_idx: int | None = None,
) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(20261218)
    dates = pd.bdate_range("2025-01-02", periods=n_days)
    industries = [
        "半导体", "软件开发", "计算机设备",  # Tech
        "银行", "煤炭开采", "石油石化",      # Cyclical
        "白酒", "化学制药", "白色家电",      # Consumer
    ]

    stock_rows = []
    basic_rows = []
    ind_rows = []
    st_rows = []
    fina_rows = []

    codes = [f"sh.{600000 + i:06d}" for i in range(n_stocks)]
    # Add 2 illiquid stocks, 1 ST stock, 1 STAR board stock to test hard filters
    illiquid_codes = {codes[0], codes[1]}
    st_code = codes[2]
    star_code = "sh.688001"
    all_codes = codes + [star_code]

    for ci, code in enumerate(all_codes):
        ind = industries[ci % len(industries)]
        ind_rows.append({
            "stock_code": code,
            "in_date": "2020-01-01",
            "out_date": None,
            "industry_l2": ind,
        })
        st_rows.append({
            "stock_code": code,
            "is_st_static": code == st_code,
        })
        fina_rows.append({
            "stock_code": code,
            "ann_date": "2024-10-30",
            "end_date": "2024-09-30",
            "roe_waa": 5.0 + (ci % 15) * 1.5,
            "ocf_to_profit": 0.6 + (ci % 5) * 0.25,
        })

        rets = rng.normal(0.0004 + (ci % 5) * 0.0001, 0.015 + (ci % 4) * 0.004, size=n_days)
        if mutate_after_idx is not None:
            rets[mutate_after_idx:] = rng.normal(-0.02, 0.05, size=n_days - mutate_after_idx)
        px = 10.0 * np.cumprod(1.0 + rets)
        base_mv = 5e9 + (ci + 1) * 8e8
        base_amt = 10_000_000.0 if code in illiquid_codes else (55_000_000.0 + (ci % 10) * 12_000_000.0)

        for ti, dt in enumerate(dates):
            c = float(px[ti])
            o = c * (1.0 + float(rng.normal(0.0, 0.005)))
            h = max(c, o) * 1.012
            lo = min(c, o) * 0.988
            amt = base_amt * (1.0 + 0.1 * np.sin(ti / 7.0 + ci))
            stock_rows.append({
                "stock_code": code,
                "trade_date": dt,
                "open": o,
                "high": h,
                "low": lo,
                "close": c,
                "volume": amt / max(c, 0.1),
                "amount_cny": amt,
                "adj_factor": 1.0,
            })
            basic_rows.append({
                "stock_code": code,
                "trade_date": dt,
                "pe_ttm": 8.0 + (ci % 20) * 1.8,
                "pb": 0.9 + (ci % 12) * 0.35,
                "ps_ttm": 1.2 + (ci % 10) * 0.4,
                "dv_ttm": 0.5 + (ci % 6) * 0.6,
                "turnover_rate_f_pct": 1.0 + (ci % 8) * 0.4,
                "total_mv_cny": base_mv * (c / 10.0),
                "circ_mv_cny": base_mv * 0.8 * (c / 10.0),
            })

    return {
        "stock_daily": pd.DataFrame(stock_rows),
        "daily_basic": pd.DataFrame(basic_rows),
        "industry_pit": pd.DataFrame(ind_rows),
        "stock_basic": pd.DataFrame(st_rows),
        "fina_indicator": pd.DataFrame(fina_rows),
    }


def _make_etf_close_frame(n_days: int = 180) -> pd.DataFrame:
    dates = pd.bdate_range("2025-01-02", periods=n_days)
    rng = np.random.default_rng(77)
    data = {
        "510300.SH": 4.0 * np.cumprod(1.0 + rng.normal(0.0005, 0.012, n_days)),
        "510500.SH": 6.0 * np.cumprod(1.0 + rng.normal(0.0006, 0.014, n_days)),
        "513100.SH": 1.5 * np.cumprod(1.0 + rng.normal(0.0007, 0.013, n_days)),
        "513500.SH": 1.6 * np.cumprod(1.0 + rng.normal(0.0006, 0.011, n_days)),
        "510900.SH": 1.1 * np.cumprod(1.0 + rng.normal(0.0004, 0.015, n_days)),
        "518880.SH": 5.5 * np.cumprod(1.0 + rng.normal(0.0005, 0.008, n_days)),
        "511260.SH": 125.0 * np.cumprod(1.0 + rng.normal(0.00015, 0.0018, n_days)),
        "511090.SH": 115.0 * np.cumprod(1.0 + rng.normal(0.00020, 0.0030, n_days)),
    }
    return pd.DataFrame(data, index=dates)


def test_both_v8_strategies_resolve_in_registry_and_validate_cards() -> None:
    specs = resolve_registry(Path("."), [FORTRESS_ID, MULTIASSET_ID])
    assert [s.strategy_id for s in specs] == [FORTRESS_ID, MULTIASSET_ID]
    assert specs[0].hold_days == 20
    assert specs[0].entry_model == "next_vwap"
    assert specs[0].default_weight == 0.0
    assert specs[1].hold_days == 20
    assert specs[1].entry_model == "next_open"
    assert specs[1].default_weight == 0.0


@pytest.mark.parametrize("engine", ["eq_blend", "static9_invvol_ir", "ind_roe_2d"])
def test_fortress_v8_engines_constraints_and_determinism(engine: str) -> None:
    ds = _make_equity_datasets(n_days=150, n_stocks=60)
    provider = _SyntheticProvider(ds)

    sig1, obs1 = build_alpha_governor_fortress_v8(
        Path("."),
        "2025-05-01",
        "2025-08-01",
        data_provider=provider,
        engine=engine,
        top_n=20,
        hold_buf=40,
        ind_cap=0.25,
    )
    sig2, obs2 = build_alpha_governor_fortress_v8(
        Path("."),
        "2025-05-01",
        "2025-08-01",
        data_provider=provider,
        engine=engine,
        top_n=20,
        hold_buf=40,
        ind_cap=0.25,
    )
    assert not sig1.empty
    assert not obs1.empty
    # 0-seed strict determinism
    pd.testing.assert_frame_equal(sig1, sig2)
    pd.testing.assert_frame_equal(obs1, obs2)

    # Hard filters: illiquid, ST, and STAR board must never appear
    selected_codes = set(sig1["stock_code"].astype(str).unique())
    assert "sh.600000" not in selected_codes  # illiquid (<30M)
    assert "sh.600001" not in selected_codes  # illiquid (<30M)
    assert "sh.600002" not in selected_codes  # ST
    assert "sh.688001" not in selected_codes  # STAR board

    # Daily weights sum to 1.0
    sums = sig1.groupby("signal_date")["target_weight"].sum()
    assert np.allclose(sums.to_numpy(), 1.0, atol=1e-6)


def test_fortress_v8_strict_pit_zero_lookahead() -> None:
    ds_base = _make_equity_datasets(n_days=150, n_stocks=55, mutate_after_idx=None)
    cutoff_date = sorted(ds_base["stock_daily"]["trade_date"].unique())[119]
    ds_mut = {k: v.copy() for k, v in ds_base.items()}
    post_mask = pd.to_datetime(ds_mut["stock_daily"]["trade_date"]) > cutoff_date
    ds_mut["stock_daily"].loc[post_mask, "close"] *= 0.65
    ds_mut["stock_daily"].loc[post_mask, "open"] *= 0.65
    ds_mut["stock_daily"].loc[post_mask, "high"] *= 0.65
    ds_mut["stock_daily"].loc[post_mask, "low"] *= 0.65
    ds_mut["stock_daily"].loc[post_mask, "amount_cny"] *= 2.5
    post_b = pd.to_datetime(ds_mut["daily_basic"]["trade_date"]) > cutoff_date
    ds_mut["daily_basic"].loc[post_b, "pe_ttm"] *= 3.0
    ds_mut["daily_basic"].loc[post_b, "pb"] *= 3.0
    sig_base, _ = build_alpha_governor_fortress_v8(
        Path("."), "2025-05-01", "2025-08-01", data_provider=_SyntheticProvider(ds_base), top_n=20,
    )
    sig_mut, _ = build_alpha_governor_fortress_v8(
        Path("."), "2025-05-01", "2025-08-01", data_provider=_SyntheticProvider(ds_mut), top_n=20,
    )

    b_pre = sig_base.loc[pd.to_datetime(sig_base["signal_date"]) <= cutoff_date].reset_index(drop=True)
    m_pre = sig_mut.loc[pd.to_datetime(sig_mut["signal_date"]) <= cutoff_date].reset_index(drop=True)
    assert not b_pre.empty
    pd.testing.assert_frame_equal(b_pre, m_pre)


def test_three_sleeve_invvol_and_ma60_treasury_parking() -> None:
    dates = pd.bdate_range("2025-01-02", periods=150)
    # Construct 3 deterministic sleeves:
    # - A-share: steady uptrend, higher vol
    # - Overseas: steady uptrend, medium vol
    # - Gold: steady uptrend for 80d, then sharp downtrend below MA60
    r_a = pd.Series(0.0015 + 0.018 * np.sin(np.arange(150)), index=dates)
    r_ov = pd.Series(0.0012 + 0.010 * np.cos(np.arange(150)), index=dates)
    r_g_vals = np.where(np.arange(150) < 80, 0.0010 + 0.004 * np.sin(np.arange(150)), -0.006)
    r_g = pd.Series(r_g_vals, index=dates)

    w = compute_three_sleeve_weights_frame(r_a, r_ov, r_g, vol_window=60, ma_window=60, rebal_step=20)
    # Weights always sum to 1.0 (unlevered)
    assert np.allclose(w.sum(axis=1).to_numpy(), 1.0, atol=1e-10)
    assert (w >= -1e-12).all().all()

    # At first rebalance (t=59, all trending up), lowest-vol gold gets the largest weight
    assert w.iloc[59]["gold"] > w.iloc[59]["overseas"] > w.iloc[59]["a_share"]
    assert w.iloc[59]["treasury"] == pytest.approx(0.0)

    # After gold crashes below MA60 (e.g. t=119), gold weight parks into treasury
    assert w.iloc[119]["gold"] == pytest.approx(0.0)
    assert w.iloc[119]["treasury"] > 0.30

    # Strict causality check: mutating tail after t=95 cannot change weights at t<=95
    r_a_mut = r_a.copy()
    r_a_mut.iloc[96:] = -0.05
    w_mut = compute_three_sleeve_weights_frame(r_a_mut, r_ov, r_g, vol_window=60, ma_window=60, rebal_step=20)
    pd.testing.assert_frame_equal(w.iloc[:96], w_mut.iloc[:96])


def test_three_sleeve_cross_market_targets_and_simulate() -> None:
    closes = _make_etf_close_frame(n_days=180)
    opens = closes.shift(1).bfill()
    amount = pd.DataFrame(1e8, index=closes.index, columns=closes.columns)
    premium = pd.DataFrame(0.0, index=closes.index, columns=closes.columns)
    benchmarks = pd.DataFrame({"000300.SH": closes["510300.SH"]}, index=closes.index)
    market = CrossMarket(opens=opens, closes=closes, amount=amount, premium=premium, benchmarks=benchmarks)

    first = closes.index[70]
    last = closes.index[-1]
    targets = build_three_sleeve_ma60_targets(market, first, last, config=ThreeSleeveConfig())
    assert not targets.empty
    assert np.allclose(targets.groupby("effective_date")["target_weight"].sum(), 1.0, atol=1e-8)

    # Runs cleanly through SAA's native cross_asset.simulate
    sim = simulate(market, targets, first, last, cost_bps=10)
    assert not sim.empty
    assert sim["nav"].notna().all()
    assert (sim["nav"] > 0).all()

    # Also test direct sleeve simulator
    r_a = closes["510300.SH"].pct_change().fillna(0.0)
    r_ov = closes[list(DEFAULT_OVERSEAS_ETFS)].pct_change().mean(axis=1).fillna(0.0)
    r_g = closes[DEFAULT_GOLD_ETF].pct_change().fillna(0.0)
    r_b = closes[list(DEFAULT_BOND_ETFS)].pct_change().mean(axis=1).fillna(0.0)
    sim2 = simulate_three_sleeve_ma60(r_a, r_ov, r_g, r_b)
    assert len(sim2) == len(closes)
    assert np.allclose(sim2[["w_a_share", "w_overseas", "w_gold", "w_treasury"]].sum(axis=1), 1.0, atol=1e-10)


def test_multiasset_3sleeve_saa_builder_combines_equity_and_etfs() -> None:
    eq_ds = _make_equity_datasets(n_days=150, n_stocks=45)
    etf_closes = _make_etf_close_frame(n_days=150)
    etf_rows = []
    for dt, row in etf_closes.iterrows():
        for code, px in row.items():
            etf_rows.append({"stock_code": code, "trade_date": dt, "close": float(px), "adj_factor": 1.0})
    eq_ds["fund_daily"] = pd.DataFrame(etf_rows)
    provider = _SyntheticProvider(eq_ds)

    signals, daily = build_alpha_governor_multiasset_3sleeve_v8(
        Path("."),
        "2025-05-01",
        "2025-07-31",
        data_provider=provider,
        use_a_share_alpha=True,
        top_n=15,
        hold_buf=30,
    )
    assert not signals.empty
    assert not daily.empty
    assert set(signals["strategy_id"].unique()) == {MULTIASSET_ID}
    # Weights sum to 1.0 on every signal date
    sums = signals.groupby("signal_date")["target_weight"].sum()
    assert np.allclose(sums.to_numpy(), 1.0, atol=1e-6)
    # Contains both ETF codes and A-share stock codes
    codes = set(signals["stock_code"].astype(str).unique())
    assert any(c in codes for c in (*DEFAULT_OVERSEAS_ETFS, DEFAULT_GOLD_ETF, *DEFAULT_BOND_ETFS))
    assert any(c.startswith("sh.600") for c in codes)
