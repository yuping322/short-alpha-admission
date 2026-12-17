"""Unit tests for the plug-and-play Defensive Crowding & Lottery Risk Filter."""
from __future__ import annotations

import numpy as np
import pandas as pd

from short_alpha_admission_extensions.strategies.defensive_crowding_filter import (
    apply_defensive_crowding_filter,
    compute_crowding_risk_panel,
)


def _make_synthetic_panel(n_days: int = 180, n_stocks: int = 40, seed: int = 42) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2025-01-02", periods=n_days)
    codes = [f"sh.{600000 + i:06d}" for i in range(n_stocks)]
    mkt_d_tr = rng.normal(0.0, 0.5, size=n_days)
    rows = []
    for j, code in enumerate(codes):
        # First 8 stocks intentionally have high crowding beta + positive lottery skew
        is_risky = j < 8
        beta = 2.5 if is_risky else 0.3
        ret = rng.normal(0.0002, 0.015, size=n_days)
        if is_risky:
            ret[::10] += 0.08  # strong positive lottery spikes
        px = 10.0 * np.cumprod(1.0 + ret)
        tr = np.maximum(0.2, 2.0 + np.cumsum(beta * mkt_d_tr * 0.05 + rng.normal(0, 0.05, size=n_days)))
        for i, d in enumerate(dates):
            rows.append({
                "stock_code": code,
                "trade_date": d.strftime("%Y-%m-%d"),
                "open": float(px[i] * (1.0 + (0.06 if (is_risky and i % 9 == 0) else 0.0))),
                "close": float(px[i]),
                "volume": float(tr[i] * 1e6),
                "turnover_rate_f_pct": float(tr[i]),
                "circ_mv_cny": 5e10,
                "dv_ttm": 0.5 if is_risky else 3.5,
            })
    return pd.DataFrame(rows)


def test_crowding_filter_excludes_high_risk_and_renormalizes_weights() -> None:
    panel = _make_synthetic_panel()
    sig_date = sorted(panel["trade_date"].unique())[-1]
    codes = sorted(panel["stock_code"].unique())
    signals = pd.DataFrame({
        "signal_date": [sig_date] * len(codes),
        "stock_code": codes,
        "target_weight": [1.0 / len(codes)] * len(codes),
    })

    filtered, stats = apply_defensive_crowding_filter(signals, panel, drop_top_pct=0.20, min_keep=10, use_dv_floor=True)
    assert stats["enabled"] is True
    assert stats["rows_after"] < stats["rows_before"]
    assert abs(float(filtered["target_weight"].sum()) - 1.0) < 1e-9
    # Majority of the intentionally risky stocks (first 8) must be excluded
    risky_set = set(codes[:8])
    surviving_risky = risky_set.intersection(set(filtered["stock_code"]))
    assert len(surviving_risky) <= 2


def test_crowding_risk_panel_strict_zero_lookahead() -> None:
    panel = _make_synthetic_panel(n_days=160, n_stocks=25, seed=7)
    cutoff = sorted(panel["trade_date"].unique())[135]
    rp_full = compute_crowding_risk_panel(panel, use_dv_floor=True)
    rp_trunc = compute_crowding_risk_panel(panel.loc[panel["trade_date"] <= cutoff].copy(), use_dv_floor=True)
    diff = (rp_full.loc[cutoff] - rp_trunc.loc[cutoff]).abs().max()
    assert float(diff) < 1e-12
