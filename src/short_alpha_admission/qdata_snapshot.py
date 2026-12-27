"""Resolve a portable qdata v2 publication once, before reading any tables."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pandas as pd


def publication(root: Path | None) -> Path | None:
    if root is None:
        return None
    root = root.expanduser()
    if root.name in {"market_data", "snapshots"}:
        root = root.parent
    directory = root / "snapshots"
    sid = os.environ.get("QDATA_SNAPSHOT_ID", "").strip() or "latest"
    if sid == "latest":
        if not directory.exists() and not (root / "canonical").exists():
            return None
        sid = (directory / "CURRENT").read_text(encoding="utf-8").strip()
    if not sid or sid == "latest" or Path(sid).name != sid:
        raise ValueError(f"Invalid qdata snapshot id {sid!r}")
    path = directory / f"{sid}.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if (
        manifest.get("snapshot_id") != sid
        or manifest.get("status") != "COMMITTED"
        or not manifest.get("partitions")
    ):
        raise ValueError(f"Invalid qdata publication: {path}")
    return path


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
