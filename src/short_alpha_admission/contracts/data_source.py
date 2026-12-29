from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

import pandas as pd


SOURCE_AUTH_FAILED_MESSAGE = (
    "SOURCE_AUTH_FAILED: verify Tushare credentials before retrying this session"
)

_SOURCE_AUTH_MARKERS = (
    "source_auth_failed",
    "tushare_tokenisrequired",
    "token不对",
    "token不正确",
    "token无效",
    "token已失效",
    "token已过期",
    "invalidtoken",
    "tokenisinvalid",
    "tokenexpired",
)


class SourceAuthenticationError(RuntimeError):
    """The data source needs operator intervention before refresh can resume."""


def is_source_auth_message(message: str) -> bool:
    normalized = str(message).casefold().replace(" ", "")
    return any(marker in normalized for marker in _SOURCE_AUTH_MARKERS)


def check_source_auth_error(exc_or_message: BaseException | str) -> None:
    """Raise a sanitized SourceAuthenticationError when upstream rejects credentials."""
    if isinstance(exc_or_message, SourceAuthenticationError):
        raise SourceAuthenticationError(SOURCE_AUTH_FAILED_MESSAGE) from None
    if is_source_auth_message(str(exc_or_message)):
        raise SourceAuthenticationError(SOURCE_AUTH_FAILED_MESSAGE) from None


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


__all__ = [
    "DataSourcePlugin", "DailySource", "SOURCE_AUTH_FAILED_MESSAGE",
    "SourceAuthenticationError", "check_source_auth_error", "is_source_auth_message",
]
