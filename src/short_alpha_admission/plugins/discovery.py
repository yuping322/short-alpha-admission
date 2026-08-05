from __future__ import annotations

import importlib
import hashlib
import os
import sys
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path
from typing import Any


CORE_PLUGIN_API_VERSION = "1"


class PluginCompatibilityError(RuntimeError):
    """Raised before Run when an extension does not satisfy the core API."""


def ensure_extension_path(project_root: Path | None = None) -> None:
    """Make a checkout's sibling extension project importable in development.

    Installed deployments use package metadata; this fallback only supports a
    source checkout and does not hard-code a concrete strategy or data source.
    """
    if project_root is None:
        return
    configured_root = os.environ.get("SAA_EXTENSIONS_ROOT")
    extension_src = (
        Path(configured_root).expanduser() / "src"
        if configured_root
        else Path(project_root) / "extensions" / "src"
    )
    if extension_src.is_dir() and str(extension_src) not in sys.path:
        sys.path.insert(0, str(extension_src))


def discover(group: str, *, project_root: Path | None = None) -> tuple[EntryPoint, ...]:
    ensure_extension_path(project_root)
    try:
        selected = tuple(entry_points(group=group))
    except TypeError:  # pragma: no cover - Python 3.10 compatibility
        selected = tuple(entry_points().get(group, ()))
    if selected:
        return selected
    # A source checkout may not have installed extension metadata.  The
    # extension project exposes one aggregate entry point through this module.
    module_name = {
        "short_alpha_admission.registry": "short_alpha_admission_extensions.registry",
        "short_alpha_admission.strategies": "short_alpha_admission_extensions.registry",
        "short_alpha_admission.data_sources": "short_alpha_admission_extensions.data_sources",
        "short_alpha_admission.policies": "short_alpha_admission_extensions.policies",
        "short_alpha_admission.coordination": "short_alpha_admission_extensions.coordination",
    }.get(group)
    if not module_name:
        return ()
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError:
        return ()
    attribute = {
        "short_alpha_admission.coordination": "coordinate_signals",
    }.get(group, "plugin")
    attribute = attribute if hasattr(module, attribute) else None
    if attribute is None:
        return ()
    return (EntryPoint(name="checkout", value=f"{module_name}:{attribute}", group=group),)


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
        source = Path(module.__file__) if getattr(module, "__file__", None) else None
        if source and source.is_file():
            digest = hashlib.sha256()
            files = sorted(source.parent.rglob("*.py")) if source.name == "__init__.py" else [source]
            for path in files:
                digest.update(str(path.relative_to(source.parent)).encode())
                digest.update(path.read_bytes())
            source_hash = digest.hexdigest()
    except (ImportError, OSError, ValueError):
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
    "ensure_extension_path", "load", "load_catalog", "plugin_metadata",
]
