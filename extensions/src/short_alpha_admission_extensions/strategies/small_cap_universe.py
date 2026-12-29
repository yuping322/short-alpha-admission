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
    history_implementation = getattr(type(provider), "universe_history", None)
    # ``MarketDataProvider`` is a Protocol whose stub method is callable but
    # returns ``None``.  Lightweight providers that only implement the legacy
    # ``universe`` method therefore need the compatibility path below; a real
    # history implementation must still fail closed on malformed/empty data.
    has_history_implementation = (
        callable(history_reader)
        and history_implementation is not MarketDataProvider.universe_history
    )
    if has_history_implementation:
        # Builders need membership snapshots for their rolling warmup as well
        # as the requested signal interval.  The longest registered warmup is
        # 400 calendar days; use a conservative common envelope so helpers can
        # enforce membership before any cross-sectional factor is computed.
        history_start = (pd.Timestamp(start) - pd.Timedelta(days=800)).strftime("%Y-%m-%d")
        assert callable(history_reader)
        history = history_reader(pool, history_start, end)
        required = {"snapshot_date", "stock_code"}
        if not isinstance(history, pd.DataFrame) or history.empty or not required.issubset(history.columns):
            raise ValueError(f"{pool} point-in-time universe history is required")
        snapshots = pd.to_datetime(history["snapshot_date"], errors="coerce")
        warmup_ts = pd.Timestamp(start) - pd.Timedelta(days=400)
        latest_before = snapshots.loc[snapshots.le(warmup_ts)].max()
        mask = snapshots.ge(warmup_ts)
        if pd.notna(latest_before):
            mask = mask | snapshots.eq(latest_before)
        signal_members = history.loc[mask, "stock_code"]
        if signal_members.dropna().empty:
            raise ValueError(f"{pool} has no point-in-time members for {start}..{end}")
        return sorted(signal_members.dropna().unique()), history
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
    return panel[panel["in_pit_universe"].astype("boolean").fillna(False)].drop(columns=["in_pit_universe"])
