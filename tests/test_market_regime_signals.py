"""Hand-computed checks for market_regime_signals.py helpers."""
from __future__ import annotations
import numpy as np, pandas as pd
from short_alpha_admission.strategies.market_regime_signals import (
    bull_bear_regime, crowding_timing, market_breadth, pcr_panic_percentile,
)
from tests._batch3_fixtures import make_panel, make_benchmark

def test_crowding_concentration_bounds():
    c = crowding_timing(make_panel())
    v = c["crowding"].dropna()
    assert ((v > 0) & (v <= 1)).all()

def test_crowding_top5pct_hand_computed():
    # 20 stocks, one day, amounts 1..20. top5% = top 1 stock = 20. share=20/210.
    rows = [dict(stock_code=f"s{i}", trade_date=pd.Timestamp("2024-01-01"), amount_cny=float(i+1)) for i in range(20)]
    c = crowding_timing(pd.DataFrame(rows), top_pct=0.05)
    assert abs(c["crowding"].iloc[0] - 20.0/210.0) < 1e-9

def test_market_breadth_bounds():
    b = market_breadth(make_panel())
    v = b["breadth"].dropna()
    assert ((v >= 0) & (v <= 1)).all()

def test_bull_bear_regime_has_is_bull_flag():
    r = bull_bear_regime(make_benchmark())
    assert "is_bull" in r.columns
    assert r["is_bull"].dropna().isin([True, False]).all()

def test_pcr_panic_empty_when_no_data():
    out = pcr_panic_percentile(pd.DataFrame(columns=["trade_date","pcr_volume"]))
    assert out.empty
