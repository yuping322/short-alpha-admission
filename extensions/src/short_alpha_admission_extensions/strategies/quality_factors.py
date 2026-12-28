"""Quality factor computation from financial indicators.

Provides functions to merge quarterly fina_indicator data into a
daily panel and compute quality scores from fundamental metrics.

Quality scoring components:
1. ROE_waa: Weighted average ROE (profitability)
2. netprofit_yoy: YoY net profit growth (growth quality)
3. ocf_to_profit: Operating cash flow / net profit (cash quality)
"""

from __future__ import annotations
from typing import Any

import numpy as np
import pandas as pd

from short_alpha_admission.data import zscore


QUALITY_COLUMNS = frozenset({"roe_waa", "netprofit_yoy", "grossprofit_margin", "ocf_to_profit"})
QUALITY_SCORE_COLUMNS = ("roe_waa", "netprofit_yoy", "ocf_to_profit")


def merge_quality_into_panel(
    panel: pd.DataFrame,
    data_provider: Any,
    request: object,
    *,
    required_columns: tuple[str, ...],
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
    required_source_columns = {"stock_code", "pub_date", *required_columns}
    missing_columns = sorted(required_source_columns.difference(fina.columns))
    if fina.empty or missing_columns:
        detail = f"; missing columns={missing_columns}" if missing_columns else ""
        raise ValueError(f"fina_indicator is required{detail}")

    fina = fina.dropna(subset=["pub_date"]).copy()
    if fina.empty:
        raise ValueError("fina_indicator has no rows with a publication date")
    # One announcement can publish more than one fiscal period (for example
    # an annual report and Q1 on the same date).  They are not duplicate
    # source records.  At that decision timestamp the most recent fiscal
    # period is the applicable state; retain it deterministically before the
    # as-of join.  A true duplicate stock/pub/stat triple remains invalid.
    fina["stat_date"] = pd.to_datetime(fina.get("stat_date"), errors="coerce")
    exact_duplicates = fina.duplicated(
        ["stock_code", "pub_date", "stat_date"], keep=False,
    )
    if exact_duplicates.any():
        raise ValueError(
            "fina_indicator contains duplicate stock/publication/report-period rows: "
            f"{int(exact_duplicates.sum())}"
        )
    if fina["stat_date"].notna().any():
        fina = fina.loc[fina["stat_date"].isna() | fina["pub_date"].ge(fina["stat_date"])].copy()
    fina = (
        fina.sort_values(["stock_code", "pub_date", "stat_date"], na_position="first")
        .drop_duplicates(["stock_code", "pub_date"], keep="last")
    )
    if fina["stat_date"].notna().any():
        stat_ns = fina["stat_date"].astype("int64")
        cummax_stat = stat_ns.groupby(fina["stock_code"], sort=False).cummax()
        fina = fina.loc[fina["stat_date"].isna() | stat_ns.ge(cummax_stat)].copy()
    fina["_pub_dt"] = pd.to_datetime(fina["pub_date"])
    panel["_trade_dt"] = pd.to_datetime(panel["trade_date"])
    # merge_asof requires identical datetime64 resolution on both sides;
    # parquet-sourced columns and freshly-constructed date ranges do not
    # always agree (e.g. datetime64[us] vs datetime64[ns]), so normalize
    # both sides explicitly rather than assuming which one needs it.
    fina["_pub_dt"] = fina["_pub_dt"].astype("datetime64[ns]")
    panel["_trade_dt"] = panel["_trade_dt"].astype("datetime64[ns]")

    requested_cols = sorted((set(QUALITY_COLUMNS) | set(required_columns)) & set(fina.columns))
    left = panel.sort_values(["_trade_dt", "stock_code"]).reset_index(drop=True)
    right = fina[["stock_code", "_pub_dt", *requested_cols]].sort_values(["_pub_dt", "stock_code"]).reset_index(drop=True)
    result = pd.merge_asof(
        left,
        right,
        left_on="_trade_dt",
        right_on="_pub_dt",
        by="stock_code",
        direction="backward",
    )
    result = result.drop(columns=["_trade_dt", "_pub_dt"], errors="ignore")
    result = result.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    for col in set(QUALITY_COLUMNS) | set(required_columns):
        if col not in result.columns:
            result[col] = np.nan
    return result


def quality_score(panel: pd.DataFrame) -> pd.Series:
    """Compute equal-weight quality composite score from ROE_waa, netprofit_yoy, ocf_to_profit.

    Each component is cross-sectional z-scored daily before the mean.
    A row is scoreable only when all three declared components are present.
    """
    missing = sorted(set(QUALITY_SCORE_COLUMNS).difference(panel.columns))
    if missing:
        raise ValueError(f"quality score requires columns: {missing}")
    scores = []
    for col in QUALITY_SCORE_COLUMNS:
        vals = pd.to_numeric(panel[col], errors="coerce")
        z = vals.groupby(panel["trade_date"], group_keys=False).transform(zscore)
        scores.append(z)
    return pd.concat(scores, axis=1).mean(axis=1, skipna=False)
