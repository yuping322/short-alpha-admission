from __future__ import annotations

from .discovery import load_single_catalog


def _catalog():
    loaded = load_single_catalog(
        "short_alpha_admission.integrations",
        kind="integration catalog",
        required_methods=("optional_contract_info", "optional_calculate_metrics"),
        required=False,
    )
    return loaded[1] if loaded is not None else None


def optional_contract_info():
    catalog = _catalog()
    return catalog.optional_contract_info() if catalog is not None else None


def optional_calculate_metrics(values):
    catalog = _catalog()
    return catalog.optional_calculate_metrics(values) if catalog is not None else None


__all__ = ["optional_calculate_metrics", "optional_contract_info"]
