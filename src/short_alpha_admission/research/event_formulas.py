"""Pure signal formulas for the event and convertible candidates.

Network history for cancellation purpose, analyst ``ann_date``, and convertible
premium is not assumed to exist. These functions are the admission definitions
the research scripts apply once a PIT table is on disk.
"""

from __future__ import annotations

import pandas as pd


def double_low(price: pd.Series, conversion_value: pd.Series) -> pd.Series:
    """Standard double-low: price plus conversion premium expressed in points."""
    premium = (price - conversion_value) / conversion_value
    return price + premium * 100


def insider_clusters(
    events: pd.DataFrame,
    *,
    window_days: int = 20,
    min_people: int = 2,
    min_amount: float = 10_000_000,
    cooldown_days: int = 20,
) -> pd.DataFrame:
    """First day a trailing window of secondary-market buys clears size and headcount."""
    required = {"stock_code", "trade_date", "person", "amount"}
    missing = required.difference(events.columns)
    if missing:
        raise ValueError(f"insider events missing {sorted(missing)}")
    frame = events.dropna(subset=["stock_code", "trade_date", "person"]).copy()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    frame["amount"] = pd.to_numeric(frame["amount"], errors="coerce").fillna(0.0)
    frame = frame.loc[frame["amount"].gt(0)]
    rows = []
    for code, group in frame.groupby("stock_code", sort=False):
        group = group.sort_values("trade_date")
        last = None
        for day in group["trade_date"].drop_duplicates():
            window = group.loc[group["trade_date"].between(day - pd.Timedelta(days=window_days), day)]
            people = int(window["person"].nunique())
            amount = float(window["amount"].sum())
            if people < min_people or amount < min_amount:
                continue
            if last is not None and day <= last + pd.Timedelta(days=cooldown_days):
                continue
            rows.append((code, day, people, amount))
            last = day
    return pd.DataFrame(rows, columns=["stock_code", "trade_date", "people", "amount"])
