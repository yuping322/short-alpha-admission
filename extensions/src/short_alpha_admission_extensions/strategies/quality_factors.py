"""Quality factor computation from financial indicators.

Provides functions to merge quarterly fina_indicator data into a
daily panel and compute quality scores from fundamental metrics.

Quality scoring components:
1. ROE_waa: Weighted average ROE (profitability)
2. netprofit_yoy: YoY net profit growth (growth quality)
3. ocf_to_profit: Operating cash flow / net profit (cash quality)
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from short_alpha_admission.data import zscore


QUALITY_COLUMNS = frozenset({"roe_waa", "netprofit_yoy", "grossprofit_margin", "ocf_to_profit"})


def merge_quality_into_panel(
    panel: pd.DataFrame,
    data_provider: object,
    request: object,
) -> pd.DataFrame:
    """Merge forward-filled fina_indicator data into a daily price panel.

    The fina_indicator data is quarterly with a pub_date (when the report
    became available).  We use merge_asof on each stock to carry the most
    recent quarterly data backward through daily dates.

    Parameters
    ----------
    panel : pd.DataFrame
        Daily panel with stock_code and trade_date columns.
    data_provider : MarketDataProvider
        Provider used to read fina_indicator dataset.
    request : DataRequest
        Request object with start/end/stock_codes.

    Returns
    -------
    pd.DataFrame
        Panel with quality columns added (roe_waa, netprofit_yoy,
        grossprofit_margin, ocf_to_profit).  Missing values are NaN.
    """
    fina = data_provider.read("fina_indicator", request)
    if fina.empty:
        for col in QUALITY_COLUMNS:
            panel[col] = np.nan
        return panel

    fina = fina.dropna(subset=["pub_date"]).copy()
    fina["_pub_dt"] = pd.to_datetime(fina["pub_date"])
    panel["_trade_dt"] = pd.to_datetime(panel["trade_date"])
    # merge_asof requires identical datetime64 resolution on both sides;
    # parquet-sourced columns and freshly-constructed date ranges do not
    # always agree (e.g. datetime64[us] vs datetime64[ns]), so normalize
    # both sides explicitly rather than assuming which one needs it.
    fina["_pub_dt"] = fina["_pub_dt"].astype("datetime64[ns]")
    panel["_trade_dt"] = panel["_trade_dt"].astype("datetime64[ns]")

    pieces = []
    for stock_code, group in panel.groupby("stock_code", sort=False):
        sub = fina[fina["stock_code"] == stock_code].sort_values("_pub_dt")
        if sub.empty:
            for col in QUALITY_COLUMNS:
                group[col] = np.nan
            pieces.append(group)
            continue
        merged = pd.merge_asof(
            group.sort_values("_trade_dt"),
            sub[["_pub_dt"] + [c for c in QUALITY_COLUMNS if c in sub.columns]],
            left_on="_trade_dt",
            right_on="_pub_dt",
            direction="backward",
        )
        merged = merged.drop(columns=["_pub_dt"], errors="ignore")
        pieces.append(merged)

    result = pd.concat(pieces, ignore_index=True)
    result = result.drop(columns=["_trade_dt"], errors="ignore")
    for col in QUALITY_COLUMNS:
        if col not in result.columns:
            result[col] = np.nan
    return result


def quality_score(panel: pd.DataFrame) -> pd.Series:
    """Compute equal-weight quality composite score from ROE_waa, netprofit_yoy, ocf_to_profit.

    Each component is cross-sectional z-scored daily before the mean.
    Missing components are skipped per row (NaN-safe mean).
    """
    cols = [c for c in ["roe_waa", "netprofit_yoy", "ocf_to_profit"] if c in panel.columns]
    if not cols:
        return pd.Series(0.0, index=panel.index)
    scores = []
    for col in cols:
        vals = pd.to_numeric(panel[col], errors="coerce")
        z = vals.groupby(panel["trade_date"], group_keys=False).transform(zscore)
        scores.append(z)
    if not scores:
        return pd.Series(0.0, index=panel.index)
    return pd.concat(scores, axis=1).mean(axis=1, skipna=True)
