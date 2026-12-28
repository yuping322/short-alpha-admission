"""Resolve a portable qdata v2 publication once, before reading any tables."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pandas as pd


def publication(root: Path | None) -> Path | None:
    # Legacy directory readers remain usable without the optional SDK.
    if root is None:
        return None
    base = root.expanduser()
    if base.name in {"market_data", "snapshots"}:
        base = base.parent
    if (os.environ.get("QDATA_SNAPSHOT_ID", "").strip() in {"", "latest"}
            and not (base / "snapshots").exists() and not (base / "canonical").exists()):
        return None
    from qdata.api.publication import publication as resolve

    return resolve(base)


def open_snapshot(path: Path) -> Any:
    import qdata

    if not qdata.__version__.startswith("2."):
        raise RuntimeError(
            "Install qdata v2 with pip install -r requirements-qdata.txt"
        )
    return qdata.open_client(path.parent.parent, snapshot=path.stem).snapshot(path.stem)


def query_frame(
    client: Any, dataset: str, start: str | None = None, end: str | None = None
) -> pd.DataFrame:
    from qdata import DataQuery

    # SAA filters and deduplicates financial revisions by publication date,
    # not by qdata's business date (the end of the reporting period).
    daily = client.contracts.get(dataset).time_semantics.business_time_field == "date"
    result = client.query(
        DataQuery(
            dataset,
            snapshot_id=client.resolved_snapshot_id,
            all_revisions=True,
            start=start if daily else None,
            end=end if daily else None,
        )
    )
    result.raise_for_failure()
    if any(w.code == "PARTITION_UNREADABLE" for w in result.warnings):
        raise RuntimeError(
            f"Unreadable qdata partition: {dataset} @ {result.snapshot_id}"
        )
    frame = result.to_pandas()
    if not frame.empty:
        frame = frame.drop(
            columns=list(result.coverage.missing_fields), errors="ignore"
        )
    return frame
