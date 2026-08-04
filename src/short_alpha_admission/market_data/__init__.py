"""Canonical, read-only market-data access for admission runs."""

from .contracts import DataContractError, DataRequest, DatasetContract
from .provider import MarketDataProvider
from .runtime import local_provider_from_config


def __getattr__(name: str):
    if name == "LocalTushareProvider":
        from short_alpha_admission_extensions.data_sources.local_tushare import LocalTushareProvider
        return LocalTushareProvider
    raise AttributeError(name)

__all__ = [
    "DataContractError",
    "DataRequest",
    "DatasetContract",
    "LocalTushareProvider",
    "MarketDataProvider",
    "local_provider_from_config",
]
