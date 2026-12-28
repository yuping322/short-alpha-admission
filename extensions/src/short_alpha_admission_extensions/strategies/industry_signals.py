"""Shared industry-level (SW L2) signal helpers for the batch3 industry family.

Used by industry_reversal_v1, industry_composite_rotation_v1, and
industry_breadth_rotation_v1. Keeping the industry-aggregation arithmetic
in one place (the same discipline as limit_up_ecology.py for the
limit-up family) prevents the three strategies from drifting to
inconsistent industry-return / crowding / breadth definitions.

=== Data / domain note ===

This project's ``industry_pit`` dataset only exposes SW **L2**
membership (``industry_l2``); there is no L1 level in the data contract
(see market_data/contracts.py). analysis_v2's industry-rotation research
used SW L1 (~31 industries); these helpers aggregate at L2 (~91
industries). Callers that need "bottom-3 industries" should use a
bottom-percentile instead (there are far more L2 buckets).

All rolling/aggregate outputs are computed so that a value on trade date
t uses only data through t (or t-1 where a forward-looking leak would
otherwise occur); callers still own the final signal-date PIT check.
"""

from __future__ import annotations
from typing import Any

import numpy as np
import pandas as pd

from .factor_utils import attach_complete_industry


MA_BREADTH_WINDOW = 20


def attach_industry(panel: pd.DataFrame, data_provider: Any, request: object) -> pd.DataFrame:
    """Left-merge SW L2 industry membership onto a daily stock panel.

    Membership must cover every stock/date row; missing evidence is blocking.
    """
    ind = data_provider.read("industry_pit", request)
    return attach_complete_industry(panel.copy(), ind)


def _daily_return(panel: pd.DataFrame) -> pd.Series:
    if "pct_change" in panel.columns:
        return pd.to_numeric(panel["pct_change"], errors="coerce") / 100.0
    return panel.groupby("stock_code", group_keys=False)["close"].transform(lambda x: x.pct_change())


def industry_daily_return(panel: pd.DataFrame) -> pd.DataFrame:
    """Equal-weight daily return per (trade_date, industry_l2).

    Returns a long frame [trade_date, industry_l2, ind_ret].
    """
    work = panel.copy()
    work["_ret"] = _daily_return(work)
    grp = work.groupby(["trade_date", "industry_l2"], as_index=False)["_ret"].mean()
    return grp.rename(columns={"_ret": "ind_ret"})


def industry_cum_return(panel: pd.DataFrame, window: int) -> pd.DataFrame:
    """Equal-weight cumulative industry return over a trailing ``window``,
    as of yesterday (shift(1)) so it is a valid T-1-known selection input.

    Returns long frame [trade_date, industry_l2, ind_cum_ret].
    """
    ir = industry_daily_return(panel)
    ir = ir.sort_values(["industry_l2", "trade_date"])
    ir["ind_cum_ret"] = (
        ir.groupby("industry_l2", group_keys=False)["ind_ret"]
        .apply(lambda x: x.shift(1).rolling(window, min_periods=max(2, window // 2)).sum())
    )
    return ir[["trade_date", "industry_l2", "ind_cum_ret"]]


def industry_reversal_factor(panel: pd.DataFrame, window: int) -> pd.DataFrame:
    """Industry reversal factor = -(trailing industry cum return).

    Higher score = weaker (more beaten-down) industry. Long frame
    [trade_date, industry_l2, ind_reversal].
    """
    ic = industry_cum_return(panel, window)
    ic["ind_reversal"] = -ic["ind_cum_ret"]
    return ic[["trade_date", "industry_l2", "ind_reversal"]]


def industry_crowding(panel: pd.DataFrame, window: int = 20) -> pd.DataFrame:
    """Industry crowding = trailing mean of the industry's share of total
    market amount (higher = more crowded), as of yesterday.

    Long frame [trade_date, industry_l2, ind_crowding].
    """
    work = panel.copy()
    work["_amt"] = pd.to_numeric(work["amount_cny"], errors="coerce").fillna(0.0)
    ind_amt = work.groupby(["trade_date", "industry_l2"], as_index=False)["_amt"].sum()
    tot = work.groupby("trade_date", as_index=False)["_amt"].sum().rename(columns={"_amt": "_tot"})
    ind_amt = ind_amt.merge(tot, on="trade_date", how="left")
    ind_amt["_share"] = ind_amt["_amt"] / ind_amt["_tot"].replace(0.0, np.nan)
    ind_amt = ind_amt.sort_values(["industry_l2", "trade_date"])
    ind_amt["ind_crowding"] = (
        ind_amt.groupby("industry_l2", group_keys=False)["_share"]
        .apply(lambda x: x.shift(1).rolling(window, min_periods=1).mean())
    )
    return ind_amt[["trade_date", "industry_l2", "ind_crowding"]]


def industry_prosperity(panel: pd.DataFrame) -> pd.DataFrame:
    """Industry prosperity = equal-weight mean of member netprofit_yoy.

    Requires ``netprofit_yoy`` already merged onto the panel
    (via quality_factors.merge_quality_into_panel). PIT-safe because the
    merge itself is asof-on-pub_date. Long frame
    [trade_date, industry_l2, ind_prosperity].
    """
    work = panel.copy()
    if "netprofit_yoy" not in work.columns:
        work["netprofit_yoy"] = np.nan
    work["_yoy"] = pd.to_numeric(work["netprofit_yoy"], errors="coerce")
    grp = work.groupby(["trade_date", "industry_l2"], as_index=False)["_yoy"].mean()
    return grp.rename(columns={"_yoy": "ind_prosperity"})


def industry_breadth_ma20(panel: pd.DataFrame, window: int = MA_BREADTH_WINDOW) -> pd.DataFrame:
    """Industry breadth = fraction of member stocks trading above their own
    MA(window), as of yesterday (shift(1)). Long frame
    [trade_date, industry_l2, ind_breadth].
    """
    work = panel.sort_values(["stock_code", "trade_date"]).copy()
    price_col = "adj_close" if "adj_close" in work.columns else "close"
    ma = work.groupby("stock_code", group_keys=False)[price_col].transform(
        lambda x: x.rolling(window, min_periods=max(2, window // 2)).mean(),
    )
    above = (work[price_col] > ma).astype(float)
    # Use yesterday's above/below flag to stay T-1-known.
    work["_above"] = above.groupby(work["stock_code"], group_keys=False).shift(1)
    grp = work.dropna(subset=["_above"]).groupby(["trade_date", "industry_l2"], as_index=False)["_above"].mean()
    return grp.rename(columns={"_above": "ind_breadth"})


def industry_attack_share(
    panel: pd.DataFrame,
    *,
    threshold: float = 0.09,
    mode: str = "high",
) -> pd.DataFrame:
    """Fraction of industry members surging >= ``threshold`` intraday or at close.

    Parameters
    ----------
    panel : pd.DataFrame
        Daily stock panel containing ``stock_code``, ``trade_date``,
        ``industry_l2``, ``close``, and ``high`` (plus ``pre_close`` if present).
    threshold : float
        Minimum surge ratio over previous close (default 0.09 = +9%).
    mode : {"high", "close"}
        ``"high"`` measures intraday peak surge ``high / pre_close - 1 >= threshold``;
        ``"close"`` measures close-to-close surge ``close / pre_close - 1 >= threshold``.

    Returns
    -------
    pd.DataFrame
        Long frame ``[trade_date, industry_l2, ind_attack_share]``.
    """
    if mode not in {"high", "close"}:
        raise ValueError(f"unsupported industry_attack_share mode: {mode}")
    work = panel.sort_values(["stock_code", "trade_date"]).copy()
    if "pre_close" in work.columns:
        prev_close = pd.to_numeric(work["pre_close"], errors="coerce")
        fallback_prev = work.groupby("stock_code", group_keys=False)["close"].shift(1)
        prev_close = prev_close.where(prev_close.gt(0.0), pd.to_numeric(fallback_prev, errors="coerce"))
    else:
        prev_close = pd.to_numeric(
            work.groupby("stock_code", group_keys=False)["close"].shift(1), errors="coerce"
        )
    num_col = "high" if (mode == "high" and "high" in work.columns) else "close"
    num = pd.to_numeric(work[num_col], errors="coerce")
    surge = (num / prev_close.replace(0.0, np.nan)) - 1.0
    work["_attack"] = surge.ge(float(threshold)).where(surge.notna(), np.nan).astype(float)
    grp = work.groupby(["trade_date", "industry_l2"], as_index=False)["_attack"].mean()
    return grp.rename(columns={"_attack": "ind_attack_share"})
