"""Large-cap vs. small-cap style rotation regime signal (I-03, Phase A).

Ports the core signal from `jk2bt-main/strategies/39 干积分-大小盘反复横跳V2.0.txt`
(MarioC), Phase A only -- signal computation and tests, following the
same incremental pattern as ``cascade_features.py`` (Phase A: research
signal only, no wiring into ``ops/regime_check.py``'s runtime, no
tradeable sleeve, no PnL). Whether/how to wire this into the activation
research channel is left as a documented next step, not implemented in
this pass.

=== Substitution disclosed ===

The source compares a bottom-mcap slice of 中证2000(399303) against a
top-mcap slice of 中证500(399905) -- two index-constituent lists this
project's ``LocalTushareProvider.universe()`` does not implement (only
``csi1000`` is available, the same standing limitation documented in
``micro_cap_core.py`` and ``c7_regime_adaptive.py``). This module
substitutes market-cap quintiles **within** the CSI1000 universe:

    small_basket_t = bottom quintile of circ_mv_cny within CSI1000 on t
    big_basket_t   = top quintile of circ_mv_cny within CSI1000 on t

This is a same-domain proxy, not the source's cross-index comparison,
and has not been validated to preserve the source's regime-detection
behaviour.

=== Formula (frozen) ===

    ret20_t          = close.pct_change(20), per stock
    mean_small_t      = mean(ret20_t) over small_basket_t
    mean_big_t        = mean(ret20_t) over big_basket_t
    ratio_t           = mean_big_t / mean_small_t

    regime_t = "BIG"   if ratio_t > 1.2
             = "SMALL"  if ratio_t <= 1.2
             = "INDETERMINATE" if mean_small_t <= 0 (source's ratio is
               undefined/misleading when the denominator is non-positive;
               this project does not silently extrapolate a sign in that
               case, unlike the source which does not guard it)

The 1.2 threshold is the source's own frozen parameter, not searched
further here.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

RET_WINDOW = 20
SMALL_QUANTILE = 0.2
BIG_QUANTILE = 0.8
BIG_SMALL_RATIO_THRESHOLD = 1.2

FEATURE_COLUMNS = ["mean_small_ret20", "mean_big_ret20", "big_small_ratio", "regime"]


def compute_style_rotation_signal(panel: pd.DataFrame) -> pd.DataFrame:
    """Compute the big/small style-rotation regime signal from a CSI1000 daily panel.

    Parameters
    ----------
    panel : pd.DataFrame
        Must contain ``stock_code``, ``trade_date``, ``close``, and
        ``circ_mv_cny`` columns (as returned by merging
        ``MarketDataProvider.read("stock_daily", ...)`` with
        ``read("daily_basic", ...)`` on ``["stock_code", "trade_date"]``).

    Returns
    -------
    pd.DataFrame
        One row per ``trade_date`` with ``FEATURE_COLUMNS``. Dates
        without enough trailing history for ``ret20`` are dropped, not
        NaN-filled, since a regime label with no supporting return data
        is not a signal.
    """
    if panel.empty:
        return pd.DataFrame(columns=["trade_date"] + FEATURE_COLUMNS)

    frame = panel.sort_values(["stock_code", "trade_date"]).copy()
    frame["ret20"] = frame.groupby("stock_code", group_keys=False)["close"].transform(
        lambda x: x.pct_change(RET_WINDOW),
    )
    mcap_rank = frame.groupby("trade_date")["circ_mv_cny"].rank(pct=True, method="average")
    frame["is_small"] = mcap_rank <= SMALL_QUANTILE
    frame["is_big"] = mcap_rank >= BIG_QUANTILE

    frame = frame.dropna(subset=["ret20"])
    if frame.empty:
        return pd.DataFrame(columns=["trade_date"] + FEATURE_COLUMNS)

    small = frame[frame["is_small"]].groupby("trade_date")["ret20"].mean().rename("mean_small_ret20")
    big = frame[frame["is_big"]].groupby("trade_date")["ret20"].mean().rename("mean_big_ret20")
    out = pd.concat([small, big], axis=1).dropna(how="all").reset_index()

    out["big_small_ratio"] = out["mean_big_ret20"] / out["mean_small_ret20"].replace(0.0, np.nan)

    def _regime(row: pd.Series) -> str:
        if pd.isna(row["mean_small_ret20"]) or row["mean_small_ret20"] <= 0:
            return "INDETERMINATE"
        if row["big_small_ratio"] > BIG_SMALL_RATIO_THRESHOLD:
            return "BIG"
        return "SMALL"

    out["regime"] = out.apply(_regime, axis=1)
    return out[["trade_date"] + FEATURE_COLUMNS]
