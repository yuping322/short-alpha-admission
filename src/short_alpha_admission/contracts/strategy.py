from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, Any

import pandas as pd


class StrategyBuilder(Protocol):
    def __call__(
        self,
        root: Path,
        start: str,
        end: str | None,
        *,
        data_provider: Any,
        **kwargs: Any,
    ) -> tuple[pd.DataFrame, pd.DataFrame]: ...


class ResearchEntryQuotes(Protocol):
    def __call__(self, provider: Any, signals: pd.DataFrame, calendar: pd.DataFrame) -> pd.DataFrame: ...


@dataclass(frozen=True)
class StrategySpec:
    """Stable runtime description supplied by a strategy extension."""

    strategy_id: str
    version: str
    builder: StrategyBuilder
    card_path: Path
    role: str
    default_weight: float
    entry_model: str
    hold_days: int
    metadata: dict[str, object] = field(default_factory=dict)
    uses_market_data_provider: bool = False
    plugin_distribution: str = ""
    plugin_version: str = ""
    plugin_api_version: str = "1"
    plugin_source_hash: str = ""
    plugin_entry_point: str = ""
    research_entry_quotes: ResearchEntryQuotes | None = None


__all__ = ["StrategyBuilder", "StrategySpec"]
