from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

import pandas as pd


class SourceAuthenticationError(RuntimeError):
    """The data source needs operator intervention before refresh can resume."""


class DataSourcePlugin(Protocol):
    plugin_api_version: str
    source_id: str
    source_version: str

    def provider_factory(
        self, provider_id: str, *, root: Path, project_root: Path, config: Any,
    ) -> Any: ...

    def normalize(self, dataset_id: str, frame: pd.DataFrame) -> pd.DataFrame: ...

    def validate(self, dataset_id: str, frame: pd.DataFrame, trade_date: str) -> Any: ...

    def publish_dataset(
        self, data_root: Path, dataset_id: str, incoming: pd.DataFrame, **kwargs: Any,
    ) -> list[dict[str, object]]: ...


class DailySource(Protocol):
    source_id: str

    def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame: ...


__all__ = ["DataSourcePlugin", "DailySource", "SourceAuthenticationError"]
