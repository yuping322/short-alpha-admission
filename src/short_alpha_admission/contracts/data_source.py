from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

import pandas as pd


class DataSourcePlugin(Protocol):
    plugin_api_version: str
    source_id: str
    source_version: str

    def provider_factory(self, *, root: Path, project_root: Path, config: Any) -> Any: ...


class DailySource(Protocol):
    source_id: str

    def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame: ...


__all__ = ["DataSourcePlugin", "DailySource"]
