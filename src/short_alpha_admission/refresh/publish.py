"""Generic publication primitives plus extension-owned layout delegation."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pandas as pd

from short_alpha_admission.plugins.data_sources import data_source_catalog


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _merge(existing: pd.DataFrame, incoming: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    existing = existing.copy()
    incoming = incoming.copy()
    date_columns = {
        column for column in set(existing.columns) | set(incoming.columns)
        if "date" in column.lower()
    }
    for key in date_columns:
        if key in existing.columns:
            existing[key] = pd.to_datetime(existing[key], errors="coerce")
        if key in incoming.columns:
            incoming[key] = pd.to_datetime(incoming[key], errors="coerce")
    combined = pd.concat([existing, incoming], ignore_index=True) if not existing.empty else incoming.copy()
    return combined.drop_duplicates(keys, keep="last").sort_values(keys).reset_index(drop=True)


def publish_dataset(
    data_root: Path,
    dataset_id: str,
    incoming: pd.DataFrame,
    *,
    stage_root: Path | None = None,
    trade_date: str | None = None,
) -> list[dict[str, object]]:
    return data_source_catalog(Path.cwd()).publish_dataset(
        data_root, dataset_id, incoming, stage_root=stage_root, trade_date=trade_date,
    )


def commit_staged_publications(data_root: Path, stage_root: Path) -> None:
    """Promote a fully prepared batch without knowing the vendor layout."""
    for staged in sorted(stage_root.rglob("*.parquet")):
        target = data_root / staged.relative_to(stage_root)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staged, target)


__all__ = ["_merge", "commit_staged_publications", "publish_dataset", "sha256"]
