from .discovery import (
    CORE_PLUGIN_API_VERSION,
    PluginCompatibilityError,
    discover,
    load,
    load_catalog,
    plugin_metadata,
)
from .registry import StrategySpec, build_registry, resolve_registry
from .policies import resolve_policy
from .integrations import optional_calculate_metrics, optional_contract_info

__all__ = [
    "CORE_PLUGIN_API_VERSION", "PluginCompatibilityError", "discover",
    "load", "load_catalog", "plugin_metadata",
    "StrategySpec", "build_registry", "resolve_registry", "resolve_policy",
    "optional_calculate_metrics", "optional_contract_info",
]
