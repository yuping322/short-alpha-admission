"""Lazy compatibility facade for optional style-rotation research features."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path

from short_alpha_admission.plugins.discovery import ensure_extension_path


def __getattr__(name: str):
    ensure_extension_path(Path(__file__).resolve().parents[2])
    try:
        return getattr(import_module("short_alpha_admission_extensions.research.style_rotation_features"), name)
    except AttributeError as exc:
        raise AttributeError(name) from exc
