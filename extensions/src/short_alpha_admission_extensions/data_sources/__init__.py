from __future__ import annotations

from pathlib import Path
from typing import Any

from .local_tushare import LocalTushareProvider, normalize_stock_code


class DataSourceCatalog:
    plugin_api_version = "1"
    catalog_id = "short_alpha_admission_extensions"
    version = "0.1.0"
    default_provider_id = "local_tushare"

    def provider_factory(self, provider_id: str, *, root: Path, project_root: Path, config: Any):
        if provider_id == "default":
            provider_id = self.default_provider_id
        if provider_id != "local_tushare":
            raise KeyError(f"unsupported data provider: {provider_id}")
        configured_data_root = getattr(config, "root", None)
        configured_factor_root = getattr(config, "factor_cache_root", None)
        data_root = Path(configured_data_root).expanduser() if configured_data_root else Path(root) / "data"
        if not data_root.is_absolute():
            data_root = (Path(project_root) / data_root).resolve()
        factor_root = Path(configured_factor_root).expanduser() if configured_factor_root else None
        if factor_root is not None and not factor_root.is_absolute():
            factor_root = (Path(project_root) / factor_root).resolve()
        return LocalTushareProvider(
            data_root,
            strict=bool(getattr(config, "strict", True)),
            factor_cache_root=factor_root,
        )

    @staticmethod
    def canonical_code(value: object) -> str:
        from .refresh_normalize import canonical_code
        return canonical_code(value)

    @staticmethod
    def normalize(dataset_id: str, frame):
        from .refresh_normalize import normalize
        return normalize(dataset_id, frame)

    @staticmethod
    def validate(dataset_id: str, frame, trade_date: str):
        from .refresh_validate import validate
        return validate(dataset_id, frame, trade_date)

    @staticmethod
    def publish_dataset(data_root: Path, dataset_id: str, incoming, **kwargs):
        from .refresh_publish import publish_dataset
        return publish_dataset(data_root, dataset_id, incoming, **kwargs)


plugin = DataSourceCatalog()

__all__ = [
    "AkshareLHBSource", "AksharePCRSource", "DataSourceCatalog",
    "EmbeddedE5CFactorSource", "ExistingE5CFactorSource", "LocalTushareProvider",
    "TushareDailySource", "normalize_stock_code", "plugin",
]


def __getattr__(name: str):
    if name in {
        "AkshareLHBSource", "AksharePCRSource", "EmbeddedE5CFactorSource",
        "ExistingE5CFactorSource", "TushareDailySource",
    }:
        from . import refresh_sources
        return getattr(refresh_sources, name)
    raise AttributeError(name)
