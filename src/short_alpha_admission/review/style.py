from __future__ import annotations

import numpy as np
import pandas as pd


def style_attribution(holdings: pd.DataFrame, prices: pd.DataFrame | None = None) -> pd.DataFrame:
    """Produce transparent exposure summaries when the shared panel has the fields.

    The first version intentionally reports exposures rather than fitting a hidden
    risk model. Missing style columns are recorded as unavailable.
    """
    if holdings.empty:
        return pd.DataFrame()
    candidates = ["circ_mv_cny", "market_cap", "vol20", "beta20", "turnover_rate_f_pct", "turnover"]
    frame = holdings.copy()
    if prices is not None and not prices.empty:
        join_cols = [c for c in candidates if c in prices.columns]
        if join_cols:
            frame = frame.merge(prices[["stock_code", "trade_date", *join_cols]],
                                on=["stock_code", "trade_date"], how="left", validate="many_to_one")
    rows = []
    for (sid, date), group in frame.groupby(["strategy_id", "trade_date"], dropna=False):
        weight = pd.to_numeric(group.get("weight"), errors="coerce").fillna(0.0)
        total = weight.sum()
        row = {"strategy_id": sid, "trade_date": date, "exposure_status": "PASS"}
        for col in candidates:
            if col in group:
                values = pd.to_numeric(group[col], errors="coerce")
                row[col] = float((values * weight).sum() / total) if total and values.notna().any() else np.nan
            else:
                row[col] = np.nan
        if all(pd.isna(row[col]) for col in candidates):
            row["exposure_status"] = "UNAVAILABLE"
        rows.append(row)
    return pd.DataFrame(rows)
