from __future__ import annotations

import importlib
import hashlib
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path
from typing import Any


CORE_PLUGIN_API_VERSION = "1"


class PluginCompatibilityError(RuntimeError):
    """Raised before Run when an extension does not satisfy the core API."""


def discover(group: str) -> tuple[EntryPoint, ...]:
    """Discover installed plugins exclusively through package metadata."""
    try:
        selected = tuple(entry_points(group=group))
    except TypeError:  # pragma: no cover - Python 3.10 compatibility
        eps: Any = entry_points()
        selected = tuple(eps.get(group, ()))
    return selected


def load(entry_point: EntryPoint) -> Any:
    return entry_point.load()


def load_catalog(
    entry_point: EntryPoint,
    *,
    kind: str,
    required_methods: tuple[str, ...],
) -> Any:
    """Load and validate a versioned extension catalog before any Run work."""
    catalog = load(entry_point)
    if callable(catalog) and not any(hasattr(catalog, name) for name in required_methods):
        catalog = catalog()
    api_version = str(getattr(catalog, "plugin_api_version", ""))
    if api_version != CORE_PLUGIN_API_VERSION:
        raise PluginCompatibilityError(
            f"{kind} plugin API {api_version or 'missing'} is incompatible with core API "
            f"{CORE_PLUGIN_API_VERSION}: {entry_point.value}"
        )
    missing = [name for name in required_methods if not callable(getattr(catalog, name, None))]
    if missing:
        raise PluginCompatibilityError(
            f"{kind} plugin is missing required methods {missing}: {entry_point.value}"
        )
    return catalog


def load_single_catalog(
    group: str,
    *,
    kind: str,
    required_methods: tuple[str, ...],
    required: bool = True,
) -> tuple[EntryPoint, Any] | None:
    """Load the sole installed catalog for a plugin capability."""
    entries = discover(group)
    if not entries:
        if required:
            raise RuntimeError(
                f"no {kind} plugin is installed; install one compatible extension distribution"
            )
        return None
    if len(entries) != 1:
        values = ", ".join(sorted(entry.value for entry in entries))
        raise RuntimeError(f"multiple {kind} plugins are installed: {values}")
    entry = entries[0]
    return entry, load_catalog(entry, kind=kind, required_methods=required_methods)


def plugin_metadata(entry_point: EntryPoint, catalog: Any) -> dict[str, str]:
    """Return the immutable identity recorded in RunPlan and Manifest."""
    distribution = getattr(entry_point, "dist", None)
    distribution_name = ""
    distribution_version = ""
    if distribution is not None:
        distribution_name = str(distribution.metadata.get("Name", ""))
        distribution_version = str(distribution.version or "")
    source_hash = ""
    try:
        module = importlib.import_module(entry_point.value.split(":", 1)[0])
        mod_file = getattr(module, "__file__", None)
        source = Path(mod_file) if isinstance(mod_file, str) and mod_file else None
        if source and source.is_file():
            digest = hashlib.sha256()
            is_package = source.name == "__init__.py" or (source.parent / "__init__.py").is_file()
            files = sorted(source.parent.rglob("*.py")) if is_package else [source]
            for path in files:
                digest.update(str(path.relative_to(source.parent)).encode())
                digest.update(path.read_bytes())
            source_hash = digest.hexdigest()
    except (OSError, ValueError):
        pass
    return {
        "distribution": distribution_name or str(getattr(catalog, "catalog_id", entry_point.name)),
        "version": distribution_version or str(getattr(catalog, "version", "")),
        "api_version": str(getattr(catalog, "plugin_api_version", "")),
        "entry_point": entry_point.value,
        "source_hash": source_hash,
    }


__all__ = [
    "CORE_PLUGIN_API_VERSION", "PluginCompatibilityError", "discover",
    "load", "load_catalog", "load_single_catalog", "plugin_metadata",
]
