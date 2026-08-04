"""Stable runtime configuration contracts and loaders.

The implementation lives in this package; the package-level exports preserve
the historical ``short_alpha_admission.config`` import surface.
"""
# ruff: noqa: F401,F403

from .card_loader import StrategyCard, load_card, validate_card_against_runtime
from .profiles import ParameterProfile, build_default_profile, profile_hash
from .runtime import (
    DataConfig,
    ExecutionScenario,
    PeriodSpec,
    RunConfig,
    StrategyAllocation,
    load_config,
    validate_config,
)

__all__ = [
    "DataConfig", "ExecutionScenario", "ParameterProfile", "PeriodSpec",
    "RunConfig", "StrategyAllocation", "StrategyCard", "build_default_profile",
    "load_card", "load_config", "profile_hash", "validate_card_against_runtime",
    "validate_config",
]
