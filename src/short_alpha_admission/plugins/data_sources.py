from __future__ import annotations

from pathlib import Path
from typing import Any

from .discovery import discover, load


def _catalog(project_root: Path):
    entries = discover("short_alpha_admission.data_sources", project_root=project_root)
    if not entries:
        raise RuntimeError(
            "no data-source extension is installed; install the sibling extensions project "
            "with `pip install -e ./extensions`"
        )
    catalogs = [load(entry) for entry in entries]
    if len(catalogs) != 1:
        raise RuntimeError("multiple data-source catalogs are installed")
    return catalogs[0]


def provider_from_config(
    provider_id: str,
    *,
    root: Path,
    project_root: Path,
    config: Any,
):
    catalog = _catalog(project_root)
    factory = getattr(catalog, "provider_factory", None)
    if not callable(factory):
        raise TypeError("data-source catalog must expose provider_factory")
    return factory(provider_id, root=Path(root), project_root=Path(project_root), config=config)


__all__ = ["provider_from_config"]
