"""Stable refresh source protocol and routing boundary.

Vendor adapters live in the separately versioned extensions project.  This
module intentionally knows only how a refresh orchestrator asks a source for
one date-scoped dataset and how several adapters are routed together.
"""
# ruff: noqa: F822
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol


class DailySource(Protocol):
    source_id: str

    def fetch(self, dataset_id: str, trade_date: str): ...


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


def __getattr__(name: str):
    """Load a concrete vendor adapter only when an extension is requested."""
    if name in {
        "AkshareLHBSource", "AksharePCRSource", "EmbeddedE5CFactorSource",
        "ExistingE5CFactorSource", "TushareDailySource",
    }:
        from short_alpha_admission.plugins.discovery import ensure_extension_path
        from pathlib import Path as _Path
        ensure_extension_path(_Path(__file__).resolve().parents[3])
        from short_alpha_admission_extensions.data_sources import refresh_sources
        return getattr(refresh_sources, name)
    raise AttributeError(name)


__all__ = [
    "AkshareLHBSource", "AksharePCRSource", "DailySource",
    "EmbeddedE5CFactorSource", "ExistingE5CFactorSource", "RoutedSource",
    "TushareDailySource", "fetched_at_utc",
]
