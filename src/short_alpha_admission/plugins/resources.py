from __future__ import annotations

from pathlib import Path

from .discovery import load_single_catalog


def extension_resource(*parts: str) -> Path:
    loaded = load_single_catalog(
        "short_alpha_admission.resources",
        kind="resource catalog",
        required_methods=("resolve",),
    )
    if loaded is None:
        raise RuntimeError("resource catalog could not be loaded")
    catalog = loaded[1]
    path = Path(catalog.resolve(*parts))
    if not path.exists():
        raise FileNotFoundError(f"extension resource is missing: {'/'.join(parts)}")
    return path


def extension_resources_root() -> Path:
    return extension_resource()


__all__ = ["extension_resource", "extension_resources_root"]
