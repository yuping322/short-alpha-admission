"""Point-in-time changes from comparable active-fund position disclosures."""
from __future__ import annotations

import numpy as np
import pandas as pd

FUND_DATASET = "fund_position_disclosures"
FIELDS = ["fund_id", "stock_code", "report_date", "pub_date", "float_pct"]


def fund_changes(disclosures: pd.DataFrame) -> pd.DataFrame:
    """Count changes only when the same fund disclosed the stock in both periods."""
    raw = disclosures[FIELDS].copy()
    raw["float_pct"] = pd.to_numeric(raw.float_pct, errors="raise")
    if (
        raw[["fund_id", "stock_code", "report_date", "pub_date"]].isna().any().any()
        or raw.fund_id.astype(str).str.strip().eq("").any()
        or not raw.float_pct.between(0, 100).all()
        or not raw.report_date.dt.is_quarter_end.all()
        or raw.pub_date.le(raw.report_date).any()
    ):
        raise ValueError("fund position disclosures contain invalid identifiers, dates or float percentages")

    # Compare quarterly top-holdings releases of the same scope. The first
    # release is frozen so a later correction cannot revise historical counts.
    keys = ["fund_id", "stock_code", "report_date"]
    quarterlies = raw.loc[raw.report_date.dt.month.isin([3, 9])].copy()
    if quarterlies.duplicated([*keys, "pub_date"]).any():
        raise ValueError("ambiguous first disclosure for fund, stock and report date")
    first = quarterlies.sort_values("pub_date").drop_duplicates(keys)
    prior = first.rename(columns={"pub_date": "prior_pub_date", "float_pct": "prior_float_pct"})
    prior["report_date"] += pd.offsets.QuarterEnd(2)
    pairs = first.merge(prior, on=keys, validate="one_to_one")
    pairs["known_date"] = pairs[["pub_date", "prior_pub_date"]].max(axis=1)
    pairs["float_change"] = pairs.float_pct - pairs.prior_float_pct
    # Late reports are isolated from the next comparable quarter.
    pairs = pairs.loc[pairs.known_date.le(pairs.report_date + pd.Timedelta(days=90))]
    return pairs.loc[pairs.float_change.ne(0)]


def fund_disclosure_scores(
    changes: pd.DataFrame, sessions: pd.DatetimeIndex, window: int = 20,
) -> pd.DataFrame:
    """Rank stocks on net breadth of disclosed increases over 20 sessions."""
    fields = ["trade_date", "stock_code", "fund_up", "fund_down", "score"]
    if changes.empty or sessions.empty:
        return pd.DataFrame(columns=fields)
    arrivals = changes.assign(
        session=sessions.searchsorted(changes.known_date, side="right"),
        fund_up=changes.float_change.gt(0).astype(int),
        fund_down=changes.float_change.lt(0).astype(int),
    )
    arrivals = arrivals.loc[arrivals.session.lt(len(sessions))]
    if arrivals.empty:
        return pd.DataFrame(columns=fields)
    counts = arrivals.groupby(["session", "stock_code"])[["fund_up", "fund_down"]].sum().unstack()
    counts = counts.reindex(np.arange(len(sessions)), fill_value=0).fillna(0)
    counts = counts.rolling(window, min_periods=1).sum()
    counts.index = sessions.rename("trade_date")
    scores = counts.stack().reset_index()
    scores["score"] = scores.fund_up - scores.fund_down
    return scores.loc[scores.fund_up.ge(3) & scores.score.gt(0), fields]
