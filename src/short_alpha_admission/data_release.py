"""Compatibility module alias for :mod:`short_alpha_admission.data.release`.

Aliasing (rather than copying names) preserves monkeypatching and other
introspection semantics for callers that still use the historical path.
"""
import sys as _sys
from .data import release as _implementation

_sys.modules[__name__] = _implementation
