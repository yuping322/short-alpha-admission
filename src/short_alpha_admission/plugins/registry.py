from __future__ import annotations

from pathlib import Path
from dataclasses import replace
from ..contracts.strategy import StrategySpec
from .discovery import load_single_catalog, plugin_metadata


def _catalog():
    loaded = load_single_catalog(
        "short_alpha_admission.registry",
        kind="strategy catalog",
        required_methods=("build_registry", "resolve_registry"),
    )
    if loaded is None:
        raise RuntimeError("strategy catalog could not be loaded")
    entry, catalog = loaded
    return catalog, plugin_metadata(entry, catalog)


def build_registry(project_root: Path) -> dict[str, StrategySpec]:
    catalog, metadata = _catalog()
    registry = dict(catalog.build_registry(Path(project_root)))
    return {key: _stamp(spec, metadata) for key, spec in registry.items()}


def resolve_registry(project_root: Path, strategy_ids: list[str] | None = None) -> list[StrategySpec]:
    catalog, metadata = _catalog()
    return [_stamp(spec, metadata) for spec in catalog.resolve_registry(Path(project_root), strategy_ids)]


def _stamp(spec: StrategySpec, metadata: dict[str, str]) -> StrategySpec:
    return replace(
        spec,
        plugin_distribution=metadata["distribution"],
        plugin_version=metadata["version"],
        plugin_api_version=metadata["api_version"],
        plugin_source_hash=spec.plugin_source_hash or metadata["source_hash"],
        plugin_entry_point=metadata["entry_point"],
    )


__all__ = ["StrategySpec", "build_registry", "resolve_registry"]
