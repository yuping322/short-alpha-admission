"""Unit, determinism, PIT causality, and dual-cap contract tests for Alpha-Governor v9.1 in SAA."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission_extensions.registry import resolve_registry
from short_alpha_admission_extensions.strategies.alpha_governor_cluster_v9 import (
    DEFAULT_CLUSTER_BLEND,
    DEFAULT_CLUSTER_CAP,
    FACTOR_IDS,
    HOLD_DAYS,
    STRATEGY_ID,
    blend_industry_and_cluster_zscore,
    build_alpha_governor_cluster_v9,
    build_dual_cap_buffered_weights,
    compute_aligned_factor_excess,
    fit_deterministic_ward_clusters,
)


class _SyntheticProvider:
    """Minimal in-memory MarketDataProvider for v9.1 contract tests."""

    def __init__(self, datasets: dict[str, pd.DataFrame]) -> None:
        self._datasets = {k: v.copy() for k, v in datasets.items()}

    def read(self, dataset: str, request: DataRequest | None = None) -> pd.DataFrame:
        df = self._datasets.get(dataset)
        if df is None or df.empty:
            return pd.DataFrame()
        out = df.copy()
        if request is not None:
            if request.stock_codes and "stock_code" in out.columns:
                out = out.loc[out["stock_code"].astype(str).isin(set(request.stock_codes))]
            if "trade_date" in out.columns:
                dt = pd.to_datetime(out["trade_date"])
                if request.start:
                    out = out.loc[dt >= pd.Timestamp(request.start)]
                if request.end:
                    out = out.loc[dt <= pd.Timestamp(request.end)]
        return out.reset_index(drop=True)


def _make_equity_datasets(n_days: int = 220, n_stocks: int = 64) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(20261220)
    dates = pd.bdate_range("2024-06-03", periods=n_days)
    industries = [
        "半导体", "软件开发", "计算机设备", "通信设备",
        "银行", "煤炭开采", "石油石化", "电力",
        "白酒", "化学制药", "白色家电", "汽车整车",
    ]
    # 4 latent cluster factors so Ward clustering finds clean structure
    cluster_factors = rng.normal(0.0003, 0.014, size=(n_days, 4))

    codes = [f"sh.{600000 + i:06d}" for i in range(n_stocks)]
    illiquid_codes = {codes[0], codes[1]}
    st_code = codes[2]
    star_code = "sh.688001"
    all_codes = codes + [star_code]

    stock_rows: list[dict] = []
    basic_rows: list[dict] = []
    ind_rows: list[dict] = []
    st_rows: list[dict] = []

    for ci, code in enumerate(all_codes):
        ind = industries[ci % len(industries)]
        ind_rows.append(
            {"stock_code": code, "in_date": "2020-01-01", "out_date": None, "industry_l2": ind}
        )
        st_rows.append({"stock_code": code, "is_st_static": code == st_code})

        c_idx = ci % 4
        idio = rng.normal(0.0001 * (ci % 5), 0.011, size=n_days)
        rets = 0.7 * cluster_factors[:, c_idx] + idio
        px = 10.0 * np.cumprod(1.0 + rets)
        base_mv = 6e9 + (ci + 1) * 1.2e9
        base_amt = 12_000_000.0 if code in illiquid_codes else (60_000_000.0 + (ci % 8) * 15_000_000.0)

        for ti, dt in enumerate(dates):
            c = float(px[ti])
            o = c * (1.0 + float(rng.normal(0.0, 0.004)))
            h = max(c, o) * 1.01
            lo = min(c, o) * 0.99
            amt = base_amt * (1.0 + 0.1 * np.sin(ti / 9.0 + ci))
            stock_rows.append(
                {
                    "stock_code": code,
                    "trade_date": dt,
                    "open": o,
                    "high": h,
                    "low": lo,
                    "close": c,
                    "volume": amt / max(c, 0.1),
                    "amount_cny": amt,
                    "adj_factor": 1.0,
                }
            )
            basic_rows.append(
                {
                    "stock_code": code,
                    "trade_date": dt,
                    "pe_ttm": 7.0 + (ci % 18) * 1.6,
                    "pb": 0.8 + (ci % 11) * 0.32,
                    "dv_ttm": 0.4 + (ci % 7) * 0.65,
                    "turnover_rate_f_pct": 0.9 + (ci % 9) * 0.35,
                    "total_mv_cny": base_mv * (c / 10.0),
                    "circ_mv_cny": base_mv * 0.8 * (c / 10.0),
                }
            )

    return {
        "stock_daily": pd.DataFrame(stock_rows),
        "daily_basic": pd.DataFrame(basic_rows),
        "industry_pit": pd.DataFrame(ind_rows),
        "stock_basic": pd.DataFrame(st_rows),
    }


def test_cluster_v9_resolves_in_registry_and_validates_card() -> None:
    specs = resolve_registry(Path("."), [STRATEGY_ID])
    assert len(specs) == 1
    spec = specs[0]
    assert spec.strategy_id == STRATEGY_ID
    assert spec.hold_days == HOLD_DAYS == 20
    assert spec.entry_model == "next_vwap"
    assert spec.default_weight == 0.0
    assert spec.role == "Window"


def test_ward_clustering_and_aligned_attribution_primitives() -> None:
    rng = np.random.default_rng(7)
    dates = pd.bdate_range("2025-01-02", periods=120)
    f_a = rng.normal(0.0, 0.01, size=120)
    f_b = rng.normal(0.0, 0.03, size=120)
    syms = [f"sh.{600000 + i:06d}" for i in range(20)]
    data = {}
    for i, s in enumerate(syms):
        base = f_a if i < 10 else f_b
        data[s] = base + rng.normal(0.0, 0.002, size=120)
    ret_df = pd.DataFrame(data, index=dates)

    # 0-seed order-invariant determinism
    m1 = fit_deterministic_ward_clusters(ret_df, syms, n_clusters=2)
    m2 = fit_deterministic_ward_clusters(ret_df, list(reversed(syms)), n_clusters=2)
    assert m1 == m2
    # Lower-vol block gets canonical cluster 0, higher-vol block gets cluster 1
    assert set(m1[s] for s in syms[:10]) == {0}
    assert set(m1[s] for s in syms[10:]) == {1}

    # Blended neutralization + aligned factor attribution
    ind_map = {s: f"IND_{i % 4}" for i, s in enumerate(syms)}
    ff = pd.DataFrame(
        {fid: rng.normal(0.0, 1.0, size=len(syms)) for fid in FACTOR_IDS},
        index=syms,
    )
    blended = blend_industry_and_cluster_zscore(
        ff, industry_map=ind_map, cluster_map=m1, cluster_blend=DEFAULT_CLUSTER_BLEND
    )
    assert blended.notna().all().all()

    fwd_r = pd.Series(0.05 * ff["ep_ttm"].to_numpy() + rng.normal(0.0, 0.01, len(syms)), index=syms)
    mv = pd.Series(np.linspace(1e10, 5e10, len(syms)), index=syms)
    long_ex, veto_ex = compute_aligned_factor_excess(
        ff, fwd_r, industry_map=ind_map, cluster_map=m1,
        cluster_blend=DEFAULT_CLUSTER_BLEND, total_mv_rmb=mv,
    )
    assert set(long_ex.keys()) == set(FACTOR_IDS)
    assert set(veto_ex.keys()) == set(FACTOR_IDS)
    assert long_ex["ep_ttm"] > 0.0


def test_dual_cap_enforces_industry_and_cluster_limits() -> None:
    syms = [f"sh.{600000 + i:06d}" for i in range(40)]
    scores = pd.Series(np.linspace(2.0, -1.0, 40), index=syms)
    mv = pd.Series(np.full(40, 2e10), index=syms)
    # 10 industries (4 stocks each), 4 clusters (10 stocks each)
    ind_map = {s: f"IND_{i % 10}" for i, s in enumerate(syms)}
    clu_map = {s: i % 4 for i, s in enumerate(syms)}

    w = build_dual_cap_buffered_weights(
        prev_weights={},
        scores=scores,
        industry_map=ind_map,
        cluster_map=clu_map,
        total_mv_rmb=mv,
        n_hold=25,
        hold_buffer=35,
        industry_cap=0.20,
        cluster_cap=DEFAULT_CLUSTER_CAP,
        max_single_weight=0.07,
        max_turnover=1.0,
    )
    assert sum(w.values()) == pytest.approx(1.0, abs=1e-6)
    assert max(w.values()) <= 0.07 + 1e-6

    ind_tot: dict[str, float] = {}
    clu_tot: dict[int, float] = {}
    for s, wt in w.items():
        ind_tot[ind_map[s]] = ind_tot.get(ind_map[s], 0.0) + wt
        clu_tot[clu_map[s]] = clu_tot.get(clu_map[s], 0.0) + wt
    assert max(ind_tot.values()) <= 0.20 + 1e-6
    assert max(clu_tot.values()) <= DEFAULT_CLUSTER_CAP + 1e-6


def test_cluster_v9_end_to_end_determinism_filters_and_weights() -> None:
    ds = _make_equity_datasets(n_days=220, n_stocks=64)
    provider = _SyntheticProvider(ds)

    sig1, meta1 = build_alpha_governor_cluster_v9(
        Path("."),
        "2024-12-02",
        "2025-04-01",
        data_provider=provider,
        top_n=24,
        hold_buf=44,
        n_clusters=4,
    )
    sig2, meta2 = build_alpha_governor_cluster_v9(
        Path("."),
        "2024-12-02",
        "2025-04-01",
        data_provider=provider,
        top_n=24,
        hold_buf=44,
        n_clusters=4,
    )
    assert not sig1.empty
    assert not meta1.empty
    assert set(sig1["strategy_id"].unique()) == {STRATEGY_ID}

    # 0-seed bit-identical determinism
    pd.testing.assert_frame_equal(sig1, sig2)
    pd.testing.assert_frame_equal(meta1, meta2)

    # Hard filters: illiquid, ST, and STAR board never appear
    selected_codes = set(sig1["stock_code"].astype(str).unique())
    assert "sh.600000" not in selected_codes
    assert "sh.600001" not in selected_codes
    assert "sh.600002" not in selected_codes
    assert "sh.688001" not in selected_codes

    # Daily weights sum to 1.0 and single-name cap holds
    sums = sig1.groupby("signal_date")["target_weight"].sum()
    assert np.allclose(sums.to_numpy(), 1.0, atol=1e-6)
    assert float(sig1["target_weight"].max()) <= 0.07 + 1e-6


def test_cluster_v9_strict_pit_zero_lookahead() -> None:
    ds_base = _make_equity_datasets(n_days=220, n_stocks=64)
    all_dates = sorted(ds_base["stock_daily"]["trade_date"].unique())
    cutoff_date = all_dates[175]

    ds_mut = {k: v.copy() for k, v in ds_base.items()}
    post_s = pd.to_datetime(ds_mut["stock_daily"]["trade_date"]) > cutoff_date
    ds_mut["stock_daily"].loc[post_s, "close"] *= 0.55
    ds_mut["stock_daily"].loc[post_s, "open"] *= 0.55
    ds_mut["stock_daily"].loc[post_s, "high"] *= 0.55
    ds_mut["stock_daily"].loc[post_s, "low"] *= 0.55
    ds_mut["stock_daily"].loc[post_s, "amount_cny"] *= 3.0
    post_b = pd.to_datetime(ds_mut["daily_basic"]["trade_date"]) > cutoff_date
    ds_mut["daily_basic"].loc[post_b, "pe_ttm"] *= 4.0
    ds_mut["daily_basic"].loc[post_b, "pb"] *= 4.0
    ds_mut["daily_basic"].loc[post_b, "dv_ttm"] *= 0.1

    sig_base, _ = build_alpha_governor_cluster_v9(
        Path("."), "2024-12-02", "2025-04-01", data_provider=_SyntheticProvider(ds_base), top_n=24, hold_buf=44, n_clusters=4
    )
    sig_mut, _ = build_alpha_governor_cluster_v9(
        Path("."), "2024-12-02", "2025-04-01", data_provider=_SyntheticProvider(ds_mut), top_n=24, hold_buf=44, n_clusters=4
    )

    b_pre = sig_base.loc[pd.to_datetime(sig_base["signal_date"]) <= cutoff_date].reset_index(drop=True)
    m_pre = sig_mut.loc[pd.to_datetime(sig_mut["signal_date"]) <= cutoff_date].reset_index(drop=True)
    assert not b_pre.empty
    pd.testing.assert_frame_equal(b_pre, m_pre)
