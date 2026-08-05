from __future__ import annotations

from pathlib import Path
from typing import Any

from .discovery import discover, load_catalog, plugin_metadata


def _catalog(project_root: Path):
    entries = discover("short_alpha_admission.data_sources", project_root=project_root)
    if not entries:
        raise RuntimeError(
            "no data-source extension is installed; install the sibling extensions project "
            "with `pip install -e ./extensions`"
        )
    catalogs = [
        load_catalog(
            entry,
            kind="data source",
            required_methods=("provider_factory", "normalize", "validate", "publish_dataset"),
        )
        for entry in entries
    ]
    if len(catalogs) != 1:
        raise RuntimeError("multiple data-source catalogs are installed")
    return catalogs[0], plugin_metadata(entries[0], catalogs[0])


def provider_from_config(
    provider_id: str,
    *,
    root: Path,
    project_root: Path,
    config: Any,
):
    catalog, metadata = _catalog(project_root)
    factory = getattr(catalog, "provider_factory", None)
    if not callable(factory):
        raise TypeError("data-source catalog must expose provider_factory")
    provider = factory(provider_id, root=Path(root), project_root=Path(project_root), config=config)
    setattr(provider, "plugin_metadata", metadata)
    setattr(provider, "plugin_api_version", metadata["api_version"])
    return provider


def data_source_catalog(project_root: Path):
    """Resolve the installed catalog for stable refresh delegation."""
    catalog, _metadata = _catalog(Path(project_root))
    return catalog


__all__ = ["data_source_catalog", "provider_from_config"]
