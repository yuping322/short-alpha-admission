"""Stable daily refresh orchestration with lazy source compatibility names."""
# ruff: noqa: F822

from .orchestrator import DailyRefresh, RefreshResult


def __getattr__(name: str):
    if name in {"AkshareLHBSource", "TushareDailySource"}:
        from . import sources

        return getattr(sources, name)
    raise AttributeError(name)


__all__ = ["AkshareLHBSource", "DailyRefresh", "RefreshResult", "TushareDailySource"]
