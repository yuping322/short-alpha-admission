from __future__ import annotations

from typing import Protocol

import pandas as pd

from .contracts import DataRequest


class MarketDataProvider(Protocol):
    """Stable project-owned boundary for market data providers."""

    provider_id: str
    api_version: str

    def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame: ...

    def universe(self, pool: str, as_of: str | None = None) -> list[str]: ...

    def universe_history(self, pool: str, start: str, end: str | None = None) -> pd.DataFrame: ...

    def known_at(self, dataset_ids: list[str], dates: pd.Series) -> pd.Series: ...
    def fetched_at(self, dataset_id: str) -> float | None:
        """Return the UNIX timestamp when a dataset was last fetched, or None if unknown."""
        ...

    def published_at(self, dataset_id: str) -> float | None:
        """Return source publication time, never the local process read time."""
        ...

    def snapshot(self) -> dict[str, object]: ...
