from __future__ import annotations

from pathlib import Path
from typing import Any

from .discovery import load_single_catalog, plugin_metadata


def _catalog():
    loaded = load_single_catalog(
        "short_alpha_admission.data_sources",
        kind="data-source catalog",
        required_methods=("provider_factory", "normalize", "validate", "publish_dataset"),
    )
    if loaded is None:
        raise RuntimeError("data-source catalog could not be loaded")
    entry, catalog = loaded
    return catalog, plugin_metadata(entry, catalog)


def provider_from_config(
    provider_id: str,
    *,
    root: Path,
    project_root: Path,
    config: Any,
):
    catalog, metadata = _catalog()
    factory = getattr(catalog, "provider_factory", None)
    if not callable(factory):
        raise TypeError("data-source catalog must expose provider_factory")
    provider = factory(provider_id, root=Path(root), project_root=Path(project_root), config=config)
    provider.plugin_metadata = metadata
    provider.plugin_api_version = metadata["api_version"]
    return provider


def data_source_catalog():
    """Resolve the installed catalog for stable refresh delegation."""
    catalog, _metadata = _catalog()
    return catalog


__all__ = ["data_source_catalog", "provider_from_config"]
