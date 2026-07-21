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

import numpy as np
import pandas as pd


MA_BREADTH_WINDOW = 20
NHNL_WINDOW = 60
GSISI_BETA_WINDOW = 60


def attach_industry(panel: pd.DataFrame, data_provider: object, request: object) -> pd.DataFrame:
    """Left-merge SW L2 industry membership onto a daily stock panel.

    Missing membership becomes ``industry_l2 == "UNKNOWN"`` (never
    dropped) so downstream group aggregations stay well-defined.
    """
    ind = data_provider.read("industry_pit", request)
    out = panel.copy()
    if ind is not None and not ind.empty:
        ind_map = ind.drop_duplicates(subset=["stock_code", "trade_date"])
        out = out.merge(
            ind_map[["stock_code", "trade_date", "industry_l2"]],
            on=["stock_code", "trade_date"], how="left", validate="many_to_one",
        )
        out["industry_l2"] = out["industry_l2"].fillna("UNKNOWN")
    else:
        out["industry_l2"] = "UNKNOWN"
    return out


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
    ma = work.groupby("stock_code", group_keys=False)["close"].transform(
        lambda x: x.rolling(window, min_periods=max(2, window // 2)).mean(),
    )
    above = (work["close"] > ma).astype(float)
    # Use yesterday's above/below flag to stay T-1-known.
    work["_above"] = above.groupby(work["stock_code"], group_keys=False).shift(1)
    grp = work.dropna(subset=["_above"]).groupby(["trade_date", "industry_l2"], as_index=False)["_above"].mean()
    return grp.rename(columns={"_above": "ind_breadth"})


def industry_nhnl(panel: pd.DataFrame, window: int = NHNL_WINDOW) -> pd.DataFrame:
    """Industry new-high / new-low ratio (anchoring effect), as of yesterday.

    ratio = (#new highs - #new lows) / #members, where a new high/low is
    yesterday's close being the max/min of the trailing ``window``.
    Long frame [trade_date, industry_l2, ind_nhnl].
    """
    work = panel.sort_values(["stock_code", "trade_date"]).copy()
    roll_max = work.groupby("stock_code", group_keys=False)["close"].transform(
        lambda x: x.rolling(window, min_periods=max(5, window // 2)).max(),
    )
    roll_min = work.groupby("stock_code", group_keys=False)["close"].transform(
        lambda x: x.rolling(window, min_periods=max(5, window // 2)).min(),
    )
    is_high = (work["close"] >= roll_max).astype(float)
    is_low = (work["close"] <= roll_min).astype(float)
    work["_nh"] = is_high.groupby(work["stock_code"], group_keys=False).shift(1)
    work["_nl"] = is_low.groupby(work["stock_code"], group_keys=False).shift(1)
    valid = work.dropna(subset=["_nh", "_nl"])
    grp = valid.groupby(["trade_date", "industry_l2"], as_index=False).agg(
        _nh=("_nh", "mean"), _nl=("_nl", "mean"),
    )
    grp["ind_nhnl"] = grp["_nh"] - grp["_nl"]
    return grp[["trade_date", "industry_l2", "ind_nhnl"]]


def industry_gsisi(panel: pd.DataFrame, benchmark: pd.DataFrame,
                   beta_window: int = GSISI_BETA_WINDOW) -> pd.DataFrame:
    """GSISI investor-sentiment scalar (Guosen): per trade date, the
    Spearman rank correlation across industries between {industry beta vs
    the benchmark} and {industry same-day return}.

    High positive value = high-beta industries leading = bullish sentiment.
    Returns a long frame [trade_date, gsisi] (one scalar per date).

    Betas are estimated from a trailing ``beta_window`` of equal-weight
    industry daily returns regressed on benchmark daily returns; the
    correlation on date t uses each industry's beta-as-of-t-1 and its
    return on t.
    """
    from scipy.stats import spearmanr

    ir = industry_daily_return(panel).copy()
    ir["trade_date"] = pd.to_datetime(ir["trade_date"])
    bm = benchmark.copy()
    bm["trade_date"] = pd.to_datetime(bm["trade_date"])
    bm_ret = pd.to_numeric(bm["daily_return"], errors="coerce")
    bm = bm.assign(bm_ret=bm_ret)[["trade_date", "bm_ret"]]
    ir = ir.merge(bm, on="trade_date", how="left")

    # rolling beta per industry = cov(ind_ret, bm_ret)/var(bm_ret) over window, shifted 1
    def _beta(g: pd.DataFrame) -> pd.Series:
        cov = g["ind_ret"].rolling(beta_window, min_periods=max(10, beta_window // 2)).cov(g["bm_ret"])
        var = g["bm_ret"].rolling(beta_window, min_periods=max(10, beta_window // 2)).var()
        return (cov / var.replace(0.0, np.nan)).shift(1)

    ir = ir.sort_values(["industry_l2", "trade_date"])
    ir["ind_beta"] = ir.groupby("industry_l2", group_keys=False).apply(_beta).reset_index(level=0, drop=True)

    rows = []
    for d, g in ir.groupby("trade_date"):
        sub = g.dropna(subset=["ind_beta", "ind_ret"])
        if len(sub) < 5 or np.ptp(sub["ind_beta"].to_numpy()) == 0 or np.ptp(sub["ind_ret"].to_numpy()) == 0:
            rows.append({"trade_date": d, "gsisi": 0.0})
            continue
        rho, _ = spearmanr(sub["ind_beta"], sub["ind_ret"])
        rows.append({"trade_date": d, "gsisi": float(rho) if np.isfinite(rho) else 0.0})
    return pd.DataFrame(rows)
