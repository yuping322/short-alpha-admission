"""Drop-in profile registry for short_alpha_admission_extensions.

Allows new live/research profiles to register themselves from standalone modules
under ``short_alpha_admission_extensions.profiles`` without editing the central
``config.py`` dictionary or causing merge conflicts across parallel tracks.
"""

from __future__ import annotations

from dataclasses import dataclass
import importlib
from pathlib import Path
import pkgutil
from typing import Any, Callable

ProfileBuilder = Callable[[Path], dict[str, Any]]


@dataclass(frozen=True)
class ProfileSpec:
    profile_id: str
    builder: ProfileBuilder
    source: str = "dropin"


_REGISTRY: dict[str, ProfileSpec] = {}
_DISCOVERED: bool = False


def register_profile(
    profile_id: str,
    builder: ProfileBuilder | None = None,
    *,
    source: str = "dropin",
    overwrite: bool = False,
) -> Any:
    """Register a profile builder directly or as a decorator."""
    key = str(profile_id).strip()
    if not key:
        raise ValueError("profile_id must be a non-empty string")

    def _decorator(fn: ProfileBuilder) -> ProfileBuilder:
        if not callable(fn):
            raise TypeError(f"profile builder for {key!r} must be callable")
        if key in _REGISTRY and not overwrite:
            raise ValueError(f"duplicate profile_id registration: {key!r}")
        _REGISTRY[key] = ProfileSpec(profile_id=key, builder=fn, source=source)
        return fn

    if builder is not None:
        return _decorator(builder)
    return _decorator


def unregister_profile(profile_id: str) -> bool:
    """Remove a dynamically registered profile (primarily for tests)."""
    return _REGISTRY.pop(str(profile_id).strip(), None) is not None


def discover_dropin_profiles(*, force: bool = False) -> tuple[str, ...]:
    """Import all drop-in modules under ``short_alpha_admission_extensions.profiles``."""
    global _DISCOVERED
    if _DISCOVERED and not force:
        return tuple(_REGISTRY.keys())
    try:
        pkg = importlib.import_module("short_alpha_admission_extensions.profiles")
    except ModuleNotFoundError:
        _DISCOVERED = True
        return tuple(_REGISTRY.keys())
    pkg_path = getattr(pkg, "__path__", None)
    if pkg_path is not None:
        for module_info in sorted(pkgutil.iter_modules(pkg_path), key=lambda m: m.name):
            if module_info.name.startswith("_"):
                continue
            importlib.import_module(f"{pkg.__name__}.{module_info.name}")
    _DISCOVERED = True
    return tuple(_REGISTRY.keys())


def registered_profile_ids(*, source: str | None = None) -> tuple[str, ...]:
    """Return all registered drop-in profile IDs in deterministic registration order."""
    discover_dropin_profiles()
    return tuple(key for key, spec in _REGISTRY.items() if source is None or spec.source == source)


def resolve_registered_profile(profile_id: str, project_root: Path) -> dict[str, Any] | None:
    """Resolve a profile mapping from the drop-in registry if registered."""
    discover_dropin_profiles()
    spec = _REGISTRY.get(str(profile_id).strip())
    if spec is None:
        return None
    mapping = spec.builder(project_root)
    if not isinstance(mapping, dict):
        raise TypeError(f"profile builder for {profile_id!r} must return dict, got {type(mapping).__name__}")
    if spec.source == "strategy-builder":
        strategies = mapping.get("strategies", [])
        if len(strategies) != 1 or strategies[0]["strategy_id"] != mapping["strategy_id"]:
            raise ValueError("Observation profile must reference one exported strategy")
        if strategies[0].get("allocation") != 0 or strategies[0].get("observe_when_zero") is not True:
            raise ValueError("Builder exports must start in zero-weight observation")
    return mapping


__all__ = [
    "ProfileBuilder",
    "ProfileSpec",
    "discover_dropin_profiles",
    "register_profile",
    "registered_profile_ids",
    "resolve_registered_profile",
    "unregister_profile",
]
