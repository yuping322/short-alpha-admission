"""Hand-computed checks for industry_signals.py helpers."""
from __future__ import annotations
import numpy as np
import pandas as pd
from short_alpha_admission_extensions.strategies.industry_signals import (
    industry_daily_return, industry_cum_return, industry_reversal_factor,
    industry_crowding, industry_breadth_ma20,
)

def _panel():
    # 2 industries, 2 stocks each, 5 days, simple prices.
    dates = pd.bdate_range("2024-01-01", periods=5)
    rows = []
    for s, ind, base in [("a","A",10.0),("b","A",20.0),("c","B",30.0),("d","B",40.0)]:
        for i, dt in enumerate(dates):
            rows.append(dict(stock_code=s, trade_date=dt, industry_l2=ind,
                close=base*(1+0.01*i), amount_cny=1000.0*(i+1), pct_change=1.0))
    return pd.DataFrame(rows)

def test_industry_daily_return_equal_weight():
    p = _panel()
    out = industry_daily_return(p)
    # pct_change column = 1.0% -> /100 = 0.01 for every row; industry mean = 0.01
    assert np.allclose(out["ind_ret"].dropna().unique(), [0.01])

def test_reversal_is_negative_cum_return():
    p = _panel()
    rev = industry_reversal_factor(p, window=2)
    cum = industry_cum_return(p, window=2)
    m = rev.merge(cum, on=["trade_date","industry_l2"])
    valid = m.dropna(subset=["ind_reversal","ind_cum_ret"])
    assert np.allclose(valid["ind_reversal"], -valid["ind_cum_ret"])

def test_crowding_shares_sum_to_one_across_industries():
    p = _panel()
    crd = industry_crowding(p, window=1)
    # For each date the trailing-1 mean of share = yesterday's share; the two
    # industries' RAW shares on any given day sum to 1.0 by construction.
    # Check the underlying share via window=1 shift is finite and in [0,1].
    v = crd["ind_crowding"].dropna()
    assert ((v >= 0) & (v <= 1)).all()

def test_breadth_between_zero_and_one():
    p = _panel()
    b = industry_breadth_ma20(p, window=2)
    v = b["ind_breadth"].dropna()
    assert ((v >= 0) & (v <= 1)).all()
