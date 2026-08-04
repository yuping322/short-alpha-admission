"""Cascade regime-transition feature pipeline (research channel, Phase A).

Ports the 12-feature CSI300 regime-transition-prediction pipeline from
analysis_v2 (`scripts/prc_predictive_cascade.py`,
`docs/research/research_findings_consolidated.md`: OOS 2024-2026
Sharpe 2.66, transition-prediction AUC 0.82) as a **feature pipeline
only**. See `cascade_model.py` for why no trained model ships with this
module.

=== Two deliberate substitutions vs. the analysis_v2 original ===

1. **Index**: analysis_v2 computes these features on CSI300. This
   project's `MarketDataProvider` contract only exposes a
   ``benchmark_csi1000`` dataset (see ``market_data/contracts.py`` --
   there is no CSI300 dataset registered). This pipeline therefore runs
   on CSI1000, the same domain as every strategy in this registry. A
   model trained on CSI300 features must not be scored against CSI1000
   features without re-validation -- this is exactly the kind of
   substitution ``cascade_model.py`` refuses to paper over silently.

2. **atr_ratio**: the true Average-True-Range ratio needs daily
   high/low. ``benchmark_csi1000`` only provides ``close`` and
   ``daily_return`` (no OHLC for the index) -- so ``atr_ratio`` here is
   a short/long realized-volatility ratio (``vol_5d / vol_20d``), not a
   literal ATR calculation. This is a labeled proxy, not a silent
   substitution: the returned column is documented as such and any
   consumer comparing feature importances against the analysis_v2
   original must account for this difference.

=== Features (12, frozen; matches analysis_v2 FEATURE_COLS order) ===

    ret_5d, ret_10d, ret_20d, ret_60d       -- close.pct_change(N)
    vol_5d, vol_10d, vol_20d, vol_60d       -- daily_return.rolling(N).std()
    skew_20d                                -- daily_return.rolling(20).skew()
    kurt_20d                                -- daily_return.rolling(20).kurt()
    atr_ratio                               -- vol_5d / vol_20d (proxy, see above)
    price_position                          -- (close - min60) / (max60 - min60)
"""

from __future__ import annotations

import numpy as np
import pandas as pd

FEATURE_COLUMNS = [
    "ret_5d", "ret_10d", "ret_20d", "ret_60d",
    "vol_5d", "vol_10d", "vol_20d", "vol_60d",
    "skew_20d", "kurt_20d", "atr_ratio", "price_position",
]

PRICE_POSITION_WINDOW = 60


def compute_cascade_features(benchmark: pd.DataFrame) -> pd.DataFrame:
    """Compute the 12 frozen Cascade features from a benchmark daily panel.

    Parameters
    ----------
    benchmark : pd.DataFrame
        Must contain ``trade_date``, ``close``, ``daily_return`` sorted
        ascending by date (as returned by
        ``MarketDataProvider.read("benchmark_csi1000", ...)``).

    Returns
    -------
    pd.DataFrame
        ``trade_date`` plus the 12 columns in ``FEATURE_COLUMNS``. Rows
        without enough trailing history for a given feature are NaN for
        that feature only (not dropped), so callers can decide their own
        minimum-history policy.
    """
    if benchmark.empty:
        return pd.DataFrame(columns=["trade_date"] + FEATURE_COLUMNS)

    frame = benchmark.sort_values("trade_date").reset_index(drop=True).copy()
    close = pd.to_numeric(frame["close"], errors="coerce")
    ret = pd.to_numeric(frame["daily_return"], errors="coerce")

    out = pd.DataFrame({"trade_date": frame["trade_date"]})
    for window in (5, 10, 20, 60):
        out[f"ret_{window}d"] = close.pct_change(window)
    for window in (5, 10, 20, 60):
        out[f"vol_{window}d"] = ret.rolling(window, min_periods=max(3, window // 2)).std()

    out["skew_20d"] = ret.rolling(20, min_periods=10).skew()
    out["kurt_20d"] = ret.rolling(20, min_periods=10).kurt()

    # Proxy for ATR ratio -- see module docstring point 2.
    out["atr_ratio"] = out["vol_5d"] / out["vol_20d"].replace(0.0, np.nan)

    roll_min = close.rolling(PRICE_POSITION_WINDOW, min_periods=PRICE_POSITION_WINDOW // 2).min()
    roll_max = close.rolling(PRICE_POSITION_WINDOW, min_periods=PRICE_POSITION_WINDOW // 2).max()
    span = (roll_max - roll_min).replace(0.0, np.nan)
    out["price_position"] = (close - roll_min) / span

    return out[["trade_date"] + FEATURE_COLUMNS]
