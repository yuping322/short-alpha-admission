"""Point-in-time universe helpers shared by small-cap strategies."""

from __future__ import annotations

import pandas as pd

from short_alpha_admission.market_data.provider import MarketDataProvider


def load_universe(
    provider: MarketDataProvider,
    pool: str,
    start: str,
    end: str | None,
) -> tuple[list[str], pd.DataFrame]:
    history_reader = getattr(provider, "universe_history", None)
    if callable(history_reader):
        history = history_reader(pool, start, end)
        if isinstance(history, pd.DataFrame) and not history.empty:
            return sorted(history["stock_code"].dropna().unique()), history
    return provider.universe(pool, as_of=end or start), pd.DataFrame()


def apply_universe_history(panel: pd.DataFrame, history: pd.DataFrame) -> pd.DataFrame:
    if panel.empty or history.empty:
        return panel
    snapshots = pd.DatetimeIndex(pd.to_datetime(history["snapshot_date"].dropna().unique())).sort_values()
    if snapshots.empty:
        return panel.iloc[0:0].copy()
    dates = pd.to_datetime(panel["trade_date"], errors="coerce")
    positions = snapshots.searchsorted(dates, side="right") - 1
    panel = panel.copy()
    panel["universe_snapshot_date"] = pd.NaT
    valid = dates.notna().to_numpy() & (positions >= 0) & (positions < len(snapshots))
    panel.loc[valid, "universe_snapshot_date"] = snapshots.take(positions[valid]).to_numpy()
    members = history[["snapshot_date", "stock_code"]].copy()
    members["snapshot_date"] = pd.to_datetime(members["snapshot_date"], errors="coerce")
    members["in_pit_universe"] = True
    panel = panel.merge(
        members.rename(columns={"snapshot_date": "universe_snapshot_date"}),
        on=["universe_snapshot_date", "stock_code"],
        how="left",
        validate="many_to_one",
    )
    return panel[panel["in_pit_universe"].fillna(False)].drop(columns=["in_pit_universe"])
