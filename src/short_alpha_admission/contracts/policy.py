from __future__ import annotations

from typing import Any, Protocol


class PolicyCatalog(Protocol):
    """Stable discovery contract for versioned control policies."""

    plugin_api_version: str
    catalog_id: str
    version: str

    def resolve_policy(self, policy_id: str) -> Any: ...


__all__ = ["PolicyCatalog"]
