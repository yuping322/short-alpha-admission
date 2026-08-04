"""Compatibility facade for the versioned regime policy extension.

The stable core owns the policy contract, while the concrete classifier is
maintained in the sibling ``extensions`` project.  Keeping this facade means
old imports continue to work during the migration.
"""
# ruff: noqa: F822

from __future__ import annotations

from importlib import import_module
from pathlib import Path

from short_alpha_admission.plugins.discovery import ensure_extension_path


def _implementation():
    ensure_extension_path(Path(__file__).resolve().parents[3])
    return import_module("short_alpha_admission_extensions.policies.regime")


def __getattr__(name: str):
    try:
        return getattr(_implementation(), name)
    except AttributeError as exc:
        raise AttributeError(name) from exc

__all__ = [
    "activation_plan",
    "daily_regime_weights",
    "market_phase",
    "market_snapshot",
    "regime_history",
]
