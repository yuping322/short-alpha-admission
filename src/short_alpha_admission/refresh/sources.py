"""Stable refresh source protocol and routing boundary.

Vendor adapters live in the separately versioned extensions project.  This
module intentionally knows only how a refresh orchestrator asks a source for
one date-scoped dataset and how several adapters are routed together.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from short_alpha_admission.contracts.data_source import DailySource


@dataclass
class RoutedSource:
    """Dispatch datasets to independent providers while preserving one receipt."""

    routes: dict[str, DailySource]
    source_id: str = "routed_daily_sources"

    def fetch(self, dataset_id: str, trade_date: str):
        try:
            return self.routes[dataset_id].fetch(dataset_id, trade_date)
        except KeyError as exc:
            raise KeyError(f"no source route for {dataset_id}") from exc

    def set_stage_path(self, stage_path: Path) -> None:
        """Pass an attempt-private staging path to stage-aware sources."""
        seen: set[int] = set()
        for source in self.routes.values():
            if id(source) in seen:
                continue
            seen.add(id(source))
            setter = getattr(source, "set_stage_path", None)
            if callable(setter):
                setter(stage_path)


def fetched_at_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


__all__ = [
    "DailySource", "RoutedSource", "fetched_at_utc",
]
