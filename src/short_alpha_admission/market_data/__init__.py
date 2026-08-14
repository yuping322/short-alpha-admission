"""Canonical, read-only market-data access for admission runs."""

from .contracts import DataContractError, DataRequest, DatasetContract
from .provider import MarketDataProvider
from .runtime import local_provider_from_config

__all__ = [
    "DataContractError",
    "DataRequest",
    "DatasetContract",
    "MarketDataProvider",
    "local_provider_from_config",
]
