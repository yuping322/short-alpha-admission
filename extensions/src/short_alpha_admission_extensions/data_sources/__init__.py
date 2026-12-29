from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from short_alpha_admission.contracts.data_source import SourceAuthenticationError

from .local_tushare import LocalTushareProvider
from .qdata_provider import QDataProvider

ENV_DATA_PROVIDER = "SAA_DATA_PROVIDER"


def _check_source_auth(message: str) -> None:
    # Tushare may raise a plain Exception with a localized API message.
    # Do not include the upstream text or credential in the daily report.
    normalized = message.casefold().replace(" ", "")
    if any(marker in normalized for marker in (
        "tushare_tokenisrequired", "token不对", "token无效", "token已失效", "token已过期",
    )):
        raise SourceAuthenticationError(
            "SOURCE_AUTH_FAILED: verify Tushare credentials before retrying this session"
        ) from None


class DataSourceCatalog:
    plugin_api_version = "1"
    catalog_id = "short_alpha_admission_extensions"
    version = "0.2.0"
    default_provider_id = "qdata"

    def provider_factory(self, provider_id: str, *, root: Path, project_root: Path, config: Any):
        if provider_id in {"default", ""}:
            provider_id = os.environ.get(ENV_DATA_PROVIDER, self.default_provider_id).strip() or self.default_provider_id
        if provider_id not in {"qdata", "local_tushare"}:
            raise KeyError(f"unsupported data provider: {provider_id}")
        configured_data_root = getattr(config, "root", None)
        data_root = Path(configured_data_root).expanduser() if configured_data_root else Path(root) / "data"
        if not data_root.is_absolute():
            data_root = (Path(project_root) / data_root).resolve()
        strict = bool(getattr(config, "strict", True))
        if provider_id == "qdata":
            return QDataProvider(
                data_root,
                qdata_root=getattr(config, "qdata_root", None),
                strict=strict,
                fallback_to_local_tushare=bool(getattr(config, "fallback_to_local_tushare", True)),
            )
        return LocalTushareProvider(
            data_root,
            strict=strict,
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

    @staticmethod
    def refresh_runtime(*, project_root: Path, data_root: Path, profile, trade_date: str, settings):
        from short_alpha_admission_extensions.commands.data_refresh import run_runtime_refresh
        try:
            result = run_runtime_refresh(project_root, data_root, profile, trade_date, settings)
        except Exception as exc:
            _check_source_auth(str(exc))
            raise
        # DailyRefresh can report vendor exceptions as per-dataset blocks.
        for block in result.get("blocked_datasets", ()):
            _check_source_auth(str(block.get("reason", "")))
        return result


plugin = DataSourceCatalog()

__all__ = [
    "AkshareLHBSource", "AksharePCRSource", "DataSourceCatalog",
    "LocalTushareProvider", "QDataProvider", "TushareDailySource", "plugin",
]


def __getattr__(name: str):
    if name in {
        "AkshareLHBSource", "AksharePCRSource", "TushareDailySource",
    }:
        from . import refresh_sources
        return getattr(refresh_sources, name)
    raise AttributeError(name)
