"""GDHS (股东户数) factor computation for the admission system.

Shareholder count data measures retail concentration:
- Decreasing shareholder count = 筹码集中 (institutional accumulation) = bullish
- Increasing shareholder count = 筹码分散 (retail crowding) = bearish

The Tushare GDHS data is quarterly forward-filled, so factors are adapted
for this data frequency pattern.

Reference: FACTOR_INVENTORY.md — GDHS (股东户数) family, 476 valid factors
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from short_alpha_admission.data import zscore


def gdhs_score(panel: pd.DataFrame) -> pd.Series:
    """Compute a composite GDHS factor score.

    Higher score = more bullish = shareholder concentration increasing.

    Components (equal-weight):
    1. gdhs_cs  : Cross-sectional z-score of (-gdhs_count_current)
                   Low shareholder count vs peers = bullish.
    2. gdhs_herfindahl: Top-10 holder concentration (Herfindahl index)
                        Higher = more concentrated within top 10 = bullish.
                        Orthogonal to gdhs_count_current (corr -0.28).
    3. gdhs_mom  : Negative gdhs_change_pct (disclosure-date signal) held forward.
                   Shareholder count decreasing = concentrating.
                   Winsorized at 1%/99% to handle extreme outliers.
    """
    components = {}

    # 1. Cross-sectional GDHS: lower shareholder count = more concentrated = bullish
    cs = -pd.to_numeric(panel.get("gdhs_count_current"), errors="coerce")
    components["gdhs_cs"] = cs.groupby(panel["trade_date"], group_keys=False).transform(zscore)

    # 2. Top-10 holder concentration: top10_herfindahl
    #    Higher Herfindahl index = more concentrated within top 10 = bullish
    #    This is orthogonal to gdhs_count_current (corr -0.28) and provides
    #    information about concentration quality, not just quantity.
    herf = pd.to_numeric(panel.get("top10_herfindahl"), errors="coerce")
    components["gdhs_herfindahl"] = herf.groupby(panel["trade_date"], group_keys=False).transform(zscore)

    # 3. Change momentum: gdhs_change_pct (only non-zero on disclosure dates)
    #    Negative change = shareholder count decreasing = concentrating = bullish
    change = -pd.to_numeric(panel.get("gdhs_change_pct"), errors="coerce")
    if not isinstance(change, pd.Series):
        change = pd.Series(change, index=panel.index) if isinstance(change, (int, float)) else pd.Series(np.nan, index=panel.index)
    # Winsorize at 1%/99% to handle extreme outliers (-6054 to +8788)
    change_clipped = change.clip(
        lower=change.quantile(0.01) if not change.dropna().empty else 0,
        upper=change.quantile(0.99) if not change.dropna().empty else 0,
    )
    components["gdhs_mom"] = change_clipped.groupby(panel["trade_date"], group_keys=False).transform(zscore)

    # Combine equal-weight (NaN-safe mean)
    scores = pd.DataFrame(components)
    score = scores.mean(axis=1, skipna=True)

    return score


def gdhs_change_signal(
    panel: pd.DataFrame,
    decay_days: int = 20,
) -> pd.Series:
    """Compute a GDHS change signal that captures disclosure events.

    On disclosure dates (gdhs_change_pct != 0), the signal is set to 
    -gdhs_change_pct (negative change = bullish). It then decays linearly 
    over *decay_days* until the next disclosure.

    This approximates the A+ Mining ``gdhs_cnt_delta_5_vwap`` factor
    adapted for quarterly-forward-filled data.
    """
    signal = -pd.to_numeric(panel.get("gdhs_change_pct"), errors="coerce")

    # On forward-filled days (gdhs_change_pct == 0, not a disclosure), 
    # carry the last non-zero signal forward with linear decay
    # Vectorized approach: groupby stock_code, ffill with decay
    result = signal.copy()
    
    # Track days since last disclosure per stock
    for stock_code, group in panel.groupby("stock_code", sort=False):
        idx = group.index
        sub = signal.loc[idx]
        
        # Find disclosure dates (non-zero gdhs_change_pct)
        disclosure_mask = sub.notna() & (sub != 0)
        disclosure_dates = idx[disclosure_mask]

        if len(disclosure_dates) == 0:
            result.loc[idx] = 0.0
            continue

        # Build days-since-disclosure vectorized
        last_signal_val = 0.0
        days_since = 0
        for i in idx:
            if i in disclosure_dates:
                last_signal_val = signal.loc[i]
                days_since = 0
            elif days_since > 0:
                decay = max(0.0, 1.0 - days_since / decay_days)
                result.loc[i] = last_signal_val * decay
                days_since += 1
            else:
                result.loc[i] = 0.0
                days_since += 1

    return result


def gdhs_cross_sectional(panel: pd.DataFrame) -> pd.Series:
    """Pure cross-sectional GDHS ranking.

    Returns daily z-score of -gdhs_count_current.
    Low shareholder count (more concentrated) scores higher.
    Always has variation since different stocks have different counts.
    """
    cs = -pd.to_numeric(panel.get("gdhs_count_current"), errors="coerce")
    return cs.groupby(panel["trade_date"], group_keys=False).transform(zscore)
