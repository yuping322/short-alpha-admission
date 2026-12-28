from __future__ import annotations

from importlib import resources
from pathlib import Path


class ResourceCatalog:
    plugin_api_version = "1"
    catalog_id = "short_alpha_admission_extensions.resources"
    version = "0.1.1"

    @staticmethod
    def resolve(*parts: str) -> Path:
        if any(not part or part in {".", ".."} or "/" in part or "\\" in part for part in parts):
            raise ValueError(f"invalid extension resource path: {parts!r}")
        return Path(str(resources.files("short_alpha_admission_extensions") / "resources")).joinpath(*parts)


plugin = ResourceCatalog()


def resource_path(*parts: str) -> Path:
    path = ResourceCatalog.resolve(*parts)
    if not path.exists():
        raise FileNotFoundError(f"extension resource is missing: {'/'.join(parts)}")
    return path


__all__ = ["ResourceCatalog", "plugin", "resource_path"]
