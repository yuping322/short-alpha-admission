from __future__ import annotations

from pathlib import Path
from dataclasses import replace
from ..contracts.strategy import StrategySpec
from .discovery import discover, load_catalog, plugin_metadata


def _catalog(project_root: Path):
    entries = discover("short_alpha_admission.registry", project_root=project_root)
    if not entries:
        raise RuntimeError(
            "no strategy extension is installed; install the sibling extensions project "
            "with `pip install -e ./extensions`"
        )
    catalogs = [
        load_catalog(entry, kind="strategy", required_methods=("build_registry", "resolve_registry"))
        for entry in entries
    ]
    if len(catalogs) != 1:
        raise RuntimeError("multiple strategy catalogs are installed; use one catalog extension")
    return catalogs[0], plugin_metadata(entries[0], catalogs[0])


def build_registry(project_root: Path) -> dict[str, StrategySpec]:
    catalog, metadata = _catalog(Path(project_root))
    registry = dict(catalog.build_registry(Path(project_root)))
    return {key: _stamp(spec, metadata) for key, spec in registry.items()}


def resolve_registry(project_root: Path, strategy_ids: list[str] | None = None) -> list[StrategySpec]:
    catalog, metadata = _catalog(Path(project_root))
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
