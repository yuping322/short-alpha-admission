"""Lazy compatibility namespace for extension-owned strategies."""

from __future__ import annotations

from importlib import import_module, util
from pathlib import Path

from short_alpha_admission.plugins.discovery import ensure_extension_path


ensure_extension_path(Path(__file__).resolve().parents[3])
try:
    _spec = util.find_spec("short_alpha_admission_extensions.strategies")
except (ImportError, ModuleNotFoundError, ValueError):
    _spec = None
__path__ = list(_spec.submodule_search_locations or ()) if _spec else []


def __getattr__(name: str):
    try:
        return getattr(import_module("short_alpha_admission_extensions.strategies"), name)
    except AttributeError as exc:
        raise AttributeError(name) from exc
