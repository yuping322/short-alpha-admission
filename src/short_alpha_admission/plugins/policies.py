from __future__ import annotations

from typing import Any

from .discovery import load_single_catalog


def _catalog():
    loaded = load_single_catalog(
        "short_alpha_admission.policies",
        kind="policy catalog",
        required_methods=("resolve_policy",),
    )
    if loaded is None:
        raise RuntimeError("policy catalog could not be loaded")
    return loaded[1]


def resolve_policy(policy_id: str) -> Any:
    """Resolve a mutable policy by stable ID through the extension catalog."""
    return _catalog().resolve_policy(str(policy_id))


__all__ = ["resolve_policy"]
