from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from short_alpha_admission.plugins.data_sources import provider_from_config


def local_provider_from_config(root: Path, project_root: Path, data_config: Any):
    """Build the project-owned provider from a runtime config.

    Both admission and paper runs use this function so a paper book cannot
    silently read a different cache or factor artifact than its review run.
    """
    # Environment overrides remain a core runtime concern; construction of a
    # concrete provider is delegated to the extension catalog.
    config = data_config
    configured_data_root = os.environ.get("SAA_DATA_ROOT")
    configured_factor_root = os.environ.get("SAA_FACTOR_CACHE_ROOT")
    if configured_data_root or configured_factor_root:
        from dataclasses import replace
        config = replace(
            data_config,
            root=configured_data_root or data_config.root,
            factor_cache_root=configured_factor_root or data_config.factor_cache_root,
        )
    return provider_from_config(
        getattr(config, "provider", "local_tushare"),
        root=root,
        project_root=project_root,
        config=config,
    )
