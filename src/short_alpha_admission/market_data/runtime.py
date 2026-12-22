from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from short_alpha_admission.plugins.data_sources import provider_from_config


def local_provider_from_config(root: Path, project_root: Path, data_config: Any):
    """Build the project-owned provider from a runtime config.

    Both admission and paper runs use this function so they cannot silently
    read different market-data roots.
    """
    # Environment overrides remain a core runtime concern; construction of a
    # concrete provider is delegated to the extension catalog.
    config = data_config
    configured_data_root = os.environ.get("SAA_DATA_ROOT")
    if configured_data_root:
        from dataclasses import replace
        config = replace(
            data_config,
            root=configured_data_root,
        )
    return provider_from_config(
        config.provider if config is not None else "default",
        root=root,
        project_root=project_root,
        config=config,
    )
