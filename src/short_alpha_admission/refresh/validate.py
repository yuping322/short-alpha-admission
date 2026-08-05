"""Stable delegation boundary for source-specific refresh validation."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from short_alpha_admission.plugins.data_sources import data_source_catalog


def validate(dataset_id: str, frame: pd.DataFrame, trade_date: str):
    return data_source_catalog(Path.cwd()).validate(dataset_id, frame, trade_date)


__all__ = ["validate"]
