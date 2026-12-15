from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from .discovery import CORE_PLUGIN_API_VERSION, PluginCompatibilityError, discover, load


def coordinate_signals(
    project_root: Path,
    core_signals: dict[str, Any],
    staging: Path,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Delegate optional cross-strategy rules to the installed extension."""
    entries = discover("short_alpha_admission.coordination")
    if not entries:
        return core_signals, []
    if len(entries) != 1:
        raise RuntimeError("multiple coordination extensions are installed")
    coordinator = load(entries[0])
    if callable(coordinator) and not hasattr(coordinator, "coordinate_signals"):
        if getattr(coordinator, "__name__", "") != "coordinate_signals":
            coordinator = coordinator()
    api_version = getattr(coordinator, "plugin_api_version", None)
    if str(api_version) != CORE_PLUGIN_API_VERSION:
        raise PluginCompatibilityError(
            f"coordination plugin {entries[0].value} uses plugin_api_version={api_version!r}, "
            f"expected {CORE_PLUGIN_API_VERSION!r}"
        )
    function: Callable[..., tuple[dict[str, Any], list[dict[str, str]]]] = getattr(
        coordinator, "coordinate_signals", coordinator,
    )
    return function(core_signals, staging)


__all__ = ["coordinate_signals"]
