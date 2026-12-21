"""Unit & strict PIT causality tests for High-Attack Spear strategies (Phase 3 SAA Extension)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission_extensions.registry import build_registry
from short_alpha_admission_extensions.strategies.high_attack_spear import (
    SPEAR1_ID,
    SPEAR3_ID,
    compute_spear_factor_panels,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _make_synthetic_daily(*, n_stocks: int = 24, n_days: int = 160, perturb_after: str | None = None) -> tuple[pd.DataFrame, dict[str, str]]:
    dates = pd.bdate_range("2024-06-03", periods=n_days)
    codes = [f"{300001 + i:06d}.SZ" if i < 12 else f"{600001 + i:06d}.SH" for i in range(n_stocks)]
    inds = ["Tech", "Semi", "Bio", "Auto", "Mach", "Chem"]
    ind_map = {c: inds[i % len(inds)] for i, c in enumerate(codes)}
    rng = np.random.default_rng(20261221)

    rows = []
    for idx, code in enumerate(codes):
        drift = 0.0022 if idx < 8 else (-0.0005 if idx >= 18 else 0.0005)
        px = 20.0 * np.cumprod(1.0 + drift + rng.normal(0.0, 0.012, size=n_days))
        for d_i, dt in enumerate(dates):
            d_str = dt.strftime("%Y-%m-%d")
            c_val = float(px[d_i])
            sales_yoy = 60.0 if idx < 8 else (25.0 if idx < 16 else 5.0)
            ps_val = 2.0 if idx < 8 else 8.0
            turn_val = 1.5 if idx < 8 else 3.0
            if perturb_after is not None and d_str > perturb_after:
                c_val *= 3.0 if idx >= 16 else 0.3
                sales_yoy = 200.0 if idx >= 16 else -20.0
            rows.append(
                {
                    "trade_date": dt,
                    "stock_code": code,
                    "adj_close": c_val,
                    "adj_high": c_val * 1.015,
                    "amount": 80_000_000.0,
                    "ps_ttm": ps_val,
                    "circ_mv": 5e9 + idx * 1e9,
                    "turnover_rate_f_pct": turn_val,
                    "q_sales_yoy": sales_yoy,
                    "d_np_yoy": 15.0 if idx < 12 else -5.0,
                    "q_roe": 8.0 if idx < 12 else 1.0,
                }
            )
    return pd.DataFrame(rows), ind_map


def test_spear_scores_strictly_causal_under_future_perturbation():
    cutoff = "2024-12-10"
    df_clean, ind_map = _make_synthetic_daily()
    df_pert, _ = _make_synthetic_daily(perturb_after=cutoff)

    p_clean = compute_spear_factor_panels(df_clean, industry_map=ind_map)
    p_pert = compute_spear_factor_panels(df_pert, industry_map=ind_map)

    for key in ("spear1_score", "spear3_score"):
        pre_clean = p_clean[key].loc[:cutoff]
        pre_pert = p_pert[key].loc[:cutoff]
        pd.testing.assert_frame_equal(pre_clean, pre_pert, check_exact=False, rtol=1e-12, atol=1e-12)


def test_spear_ranks_growth_leaders_above_laggards():
    df, ind_map = _make_synthetic_daily()
    panels = compute_spear_factor_panels(df, industry_map=ind_map)
    last_s1 = panels["spear1_score"].iloc[-1].dropna()
    last_s3 = panels["spear3_score"].iloc[-1].dropna()
    assert len(last_s1) >= 6
    assert len(last_s3) >= 6
    # Growth leaders (first 8 stocks) must dominate top-5
    top5_s1 = set(last_s1.nlargest(5).index)
    leaders = {f"{300001 + i:06d}.SZ" for i in range(8)}
    assert len(top5_s1 & leaders) >= 4


def test_spear3_seasonal_pead_boost_only_triggers_in_filing_months():
    df, ind_map = _make_synthetic_daily()
    dates = sorted(df["trade_date"].unique())
    codes = sorted(df["stock_code"].unique())
    pead_wide = pd.DataFrame(1.0, index=dates, columns=codes)

    p_no = compute_spear_factor_panels(df, industry_map=ind_map, pead_active_wide=None)
    p_yes = compute_spear_factor_panels(df, industry_map=ind_map, pead_active_wide=pead_wide)

    diff = (p_yes["spear3_score"] - p_no["spear3_score"]).dropna(how="all")
    oct_dates = [d for d in diff.index if pd.Timestamp(d).month == 10]
    nov_dates = [d for d in diff.index if pd.Timestamp(d).month == 11]
    assert oct_dates and nov_dates
    assert np.isclose(diff.loc[oct_dates[-1]].dropna().mean(), 0.20, atol=1e-6)
    assert np.isclose(diff.loc[nov_dates[-1]].dropna().mean(), 0.0, atol=1e-6)


def test_spear_strategies_registered_in_saa_registry():
    reg = build_registry(PROJECT_ROOT)
    for sid in (SPEAR1_ID, SPEAR3_ID):
        assert sid in reg, f"{sid} missing from SAA registry"
        spec = reg[sid]
        assert spec.card_path.exists(), f"Missing card YAML: {spec.card_path}"
        assert callable(spec.builder)


def test_spear4_and_spear5_registered_and_pit_causal() -> None:
    from pathlib import Path
    from short_alpha_admission_extensions.registry import build_registry
    from short_alpha_admission_extensions.strategies.high_attack_spear import (
        SPEAR4_ID,
        SPEAR5_ID,
        compute_spear_factor_panels,
    )

    reg = build_registry(Path(__file__).resolve().parents[1])
    assert SPEAR4_ID in reg
    assert SPEAR5_ID in reg

    rng = np.random.default_rng(7)
    dates = pd.bdate_range("2025-01-02", periods=180)
    syms = [f"{600000 + i:06d}.SH" for i in range(15)]
    rows = []
    for j, s in enumerate(syms):
        rets = rng.normal(0.002, 0.02, size=len(dates))
        close = 10.0 * np.exp(np.cumsum(rets))
        open_ = close * (1.0 - rng.normal(0.0, 0.005, size=len(dates)))
        open_[140] = close[139] * 1.04
        close[140] = open_[140] * 1.02
        high = np.maximum(open_, close) * 1.015
        low = np.minimum(open_, close) * 0.99
        for i, d in enumerate(dates):
            rows.append({
                "trade_date": d,
                "stock_code": s,
                "adj_open": open_[i],
                "adj_high": high[i],
                "adj_low": low[i],
                "adj_close": close[i],
                "amount": 6e7,
                "circ_mv": 1e10 * (1 + j * 0.2),
                "ps_ttm": 2.5,
                "turnover_rate_f_pct": 2.0,
                "q_sales_yoy": 35.0,
                "d_np_yoy": 10.0,
                "q_roe": 6.0,
                "repurchase_amount": 5e7 if i == 135 else 0.0,
            })
    daily = pd.DataFrame(rows)
    res_full = compute_spear_factor_panels(daily)
    assert res_full["spear4_score"].notna().sum().sum() > 0
    assert res_full["spear5_score"].notna().sum().sum() > 0

    cut_dt = dates[150]
    daily_pert = daily.copy()
    mask_fut = daily_pert["trade_date"] > cut_dt
    daily_pert.loc[mask_fut, ["adj_open", "adj_high", "adj_low", "adj_close", "repurchase_amount"]] *= 5.0
    res_pert = compute_spear_factor_panels(daily_pert)
    for k in ("spear4_score", "spear5_score"):
        pd.testing.assert_frame_equal(
            res_full[k].loc[:cut_dt],
            res_pert[k].loc[:cut_dt],
            check_exact=False,
            rtol=0.0,
            atol=1e-12,
        )
