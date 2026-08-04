from __future__ import annotations

import importlib
import os
import sys
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path
from typing import Any


CORE_PLUGIN_API_VERSION = "1"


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
    attribute = "plugin" if hasattr(module, "plugin") else None
    if attribute is None:
        return ()
    return (EntryPoint(name="checkout", value=f"{module_name}:{attribute}", group=group),)


def load(entry_point: EntryPoint) -> Any:
    return entry_point.load()


__all__ = ["CORE_PLUGIN_API_VERSION", "discover", "ensure_extension_path", "load"]
