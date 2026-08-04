"""Compatibility facade for the versioned activation policy extension."""
# ruff: noqa: F822

from __future__ import annotations

from importlib import import_module
from pathlib import Path

from short_alpha_admission.plugins.discovery import ensure_extension_path


def _implementation():
    ensure_extension_path(Path(__file__).resolve().parents[3])
    return import_module("short_alpha_admission_extensions.policies.activation")


def __getattr__(name: str):
    try:
        return getattr(_implementation(), name)
    except AttributeError as exc:
        raise AttributeError(name) from exc

__all__ = ["build_activation", "load_activation_policy"]
