"""Stable delegation boundary for source-specific normalization."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from short_alpha_admission.plugins.data_sources import data_source_catalog


def normalize(dataset_id: str, frame: pd.DataFrame) -> pd.DataFrame:
    return data_source_catalog(Path.cwd()).normalize(dataset_id, frame)


def canonical_code(value: object) -> str:
    return data_source_catalog(Path.cwd()).canonical_code(value)


__all__ = ["canonical_code", "normalize"]
