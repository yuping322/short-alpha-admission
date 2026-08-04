# ruff: noqa: F401,F403
import sys as _sys
from .paper import book as _implementation

_sys.modules[__name__] = _implementation
