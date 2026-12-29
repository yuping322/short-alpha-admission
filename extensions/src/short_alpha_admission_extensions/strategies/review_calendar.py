"""Optional calendar for isolated candidate runs. Never infer phase from a price panel."""

from __future__ import annotations

from dataclasses import dataclass
import pandas as pd


@dataclass(frozen=True)
class ReviewCalendar:
    sessions: pd.DatetimeIndex
    anchor: pd.Timestamp
    strict_replay: bool = False

    def __post_init__(self):
        days = self.sessions
        if (
            days.hasnans
            or days.tz is not None
            or not days.is_unique
            or not days.is_monotonic_increasing
            or not days.equals(days.normalize())
            or self.anchor not in days
        ):
            raise ValueError("need ordered unique open dates including the anchor")

    def index(self, day):
        return self.sessions.get_loc(pd.Timestamp(day)) - self.sessions.get_loc(
            self.anchor
        )

    def required_sessions(self, through, warmup: int) -> pd.DatetimeIndex:
        """Open sessions required to rebuild the buffer with an empty initial book."""
        start = self.sessions.get_loc(self.anchor)
        end = self.sessions.get_loc(pd.Timestamp(through))
        if warmup < 0 or start < warmup or end < start:
            raise ValueError("calendar lacks warmup or replay sessions")
        return self.sessions[start - warmup : end + 1]

    def check_coverage(self, dates, through, warmup: int, dataset: str):
        required = self.required_sessions(through, warmup)
        actual = pd.DatetimeIndex(pd.to_datetime(dates)).unique()
        missing = required.difference(actual)
        if not missing.empty:
            raise ValueError(f"{dataset} missing replay or warmup session {missing[0].date()}")
        extra = actual[(actual >= required[0]) & (actual <= required[-1])].difference(required)
        if not extra.empty:
            raise ValueError(f"{dataset} outside calendar on {extra[0].date()}")

    def due(self, day, step):
        if step <= 0:
            raise ValueError("positive rebalance interval required")
        n = self.index(day)
        return n >= 0 and n % step == 0

    def mask(self, dates, step):
        if step <= 0:
            raise ValueError("positive rebalance interval required")
        days = pd.to_datetime(dates)
        if not days.isin(self.sessions).all():
            raise ValueError("price date outside exchange calendar")
        return days.isin(self.sessions[self.sessions.get_loc(self.anchor) :: step])

    def status(self, day, step):
        n = self.index(day)
        due = self.due(day, step)
        origin = self.sessions.get_loc(self.anchor)
        last = origin + (n // step) * step
        nxt = origin if n < 0 else last + step
        return dict(
            anchor=self.anchor,
            step=step,
            due=due,
            last_due=self.sessions[last] if n >= 0 else None,
            next_due=self.sessions[nxt] if nxt < len(self.sessions) else None,
        )


def review_pools(provider, pools, start, end):
    """Keep each component snapshot independent, including asynchronous updates."""
    from .jq_complement_common import universe_codes

    codes = set()
    histories = []
    for pool in pools:
        members, history = universe_codes(provider, pool, start, end)
        if not members or history.empty:
            raise ValueError(f"missing index membership for {pool}")
        codes.update(members)
        histories.append(history)
    return sorted(codes), histories


def strict_members(panel, frames, required_dates):
    """Join each index independently as-of. Their snapshot dates may differ."""
    from .small_cap_universe import apply_universe_history

    parts = []
    for history in frames:
        if (
            not isinstance(history, pd.DataFrame)
            or history.empty
            or not {"snapshot_date", "stock_code"} <= set(history)
        ):
            raise ValueError("missing index membership")
        h = history[["snapshot_date", "stock_code"]].drop_duplicates().copy()
        h["snapshot_date"] = pd.to_datetime(h.snapshot_date)
        if h.isna().any().any():
            raise ValueError("invalid index membership")
        snapshots = pd.DatetimeIndex(h.snapshot_date.unique()).sort_values()
        valid = snapshots.get_indexer(
            required_dates, method="pad", tolerance=pd.Timedelta(days=40)
        )
        if (valid < 0).any():
            raise ValueError("missing or stale as-of index membership")
        parts.append(apply_universe_history(panel, h))
    return pd.concat(parts, ignore_index=True).drop_duplicates(
        ["trade_date", "stock_code"]
    )
