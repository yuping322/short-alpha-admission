from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .local_tushare import LocalTushareProvider


def local_provider_from_config(root: Path, project_root: Path, data_config: Any) -> LocalTushareProvider:
    """Build the project-owned provider from a runtime config.

    Both admission and paper runs use this function so a paper book cannot
    silently read a different cache or factor artifact than its review run.
    """
    configured_data_root = os.environ.get("SAA_DATA_ROOT") or data_config.root
    data_root = Path(configured_data_root).expanduser() if configured_data_root else root / "data"
    if not data_root.is_absolute():
        data_root = (project_root / data_root).resolve()
    configured_factor_root = os.environ.get("SAA_FACTOR_CACHE_ROOT") or data_config.factor_cache_root
    factor_cache_root = Path(configured_factor_root).expanduser() if configured_factor_root else None
    if factor_cache_root is not None and not factor_cache_root.is_absolute():
        factor_cache_root = (project_root / factor_cache_root).resolve()
    return LocalTushareProvider(data_root, strict=data_config.strict, factor_cache_root=factor_cache_root)
