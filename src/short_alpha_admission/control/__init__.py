"""Stable control contracts with lazily loaded policy compatibility names."""

from .allocation import AllocationDecision, allocation_ledger, resolve_base_allocations

_LAZY_MODULES = {
    "activation": "short_alpha_admission.control.activation",
    "activation_plan": "short_alpha_admission.control.regime",
    "build_activation": "short_alpha_admission.control.activation",
    "combined_rotation_factors": "short_alpha_admission.control.rotation",
    "daily_regime_weights": "short_alpha_admission.control.regime",
    "e5c_rotation_factor": "short_alpha_admission.control.rotation",
    "e5c_rotation_factor_for_e5c": "short_alpha_admission.control.rotation",
    "e5c_rotation_from_features": "short_alpha_admission.control.rotation",
    "get_rotation_factor": "short_alpha_admission.control.rotation",
    "load_activation_policy": "short_alpha_admission.control.activation",
    "market_phase": "short_alpha_admission.control.regime",
    "market_snapshot": "short_alpha_admission.control.regime",
    "regime_history": "short_alpha_admission.control.regime",
    "rotation_summary": "short_alpha_admission.control.rotation",
}


def __getattr__(name: str):
    module_name = _LAZY_MODULES.get(name)
    if module_name is None:
        raise AttributeError(name)
    from importlib import import_module

    return getattr(import_module(module_name), name)


__all__ = [
    "AllocationDecision", "allocation_ledger", "resolve_base_allocations",
    *sorted(_LAZY_MODULES),
]
