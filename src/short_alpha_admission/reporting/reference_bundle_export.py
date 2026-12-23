"""Read-only live_reference_bundle exporter for standalone strategy-evaluation."""

from __future__ import annotations

import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

import pandas as pd

from short_alpha_admission.infrastructure.files import canonical_json_dumps, atomic_write_parquet

DEFAULT_PRODUCTION_FEEDS: tuple[str, ...] = (
    "fulla_daily",
    "fulla_financial_pit",
    "lixinger_forensics",
    "c2_overnight_futures",
    "csi_index_notices",
)


def _atomic_write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = canonical_json_dumps(payload, indent=2, ensure_ascii=False, sanitize_non_finite=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def export_live_reference_bundle(
    output_dir: str | Path,
    *,
    live_engine_returns: pd.DataFrame,
    pit_factors_5f: pd.DataFrame,
    bundle_version: str,
    production_feeds: Iterable[str] = DEFAULT_PRODUCTION_FEEDS,
    generated_at: str | None = None,
) -> Path:
    """Export read-only reference bundle consumed by strategy-evaluation Gate 1 & Gate 4."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    atomic_write_parquet(live_engine_returns.reset_index(drop=True), out / "live_engine_returns.parquet")
    atomic_write_parquet(pit_factors_5f.reset_index(drop=True), out / "pit_factors_5f.parquet")

    feeds_list = sorted({str(f) for f in production_feeds})
    _atomic_write_json(out / "production_feeds_catalog.json", {"feeds": feeds_list})
    meta: dict[str, object] = {
        "schema_version": "live_reference_bundle/1.0",
        "bundle_version": str(bundle_version),
        "generated_at": generated_at or datetime.now(timezone.utc).isoformat(),
        "production_feeds": feeds_list,
        "live_engines": [str(c) for c in live_engine_returns.columns if c != "date"],
    }
    _atomic_write_json(out / "bundle_meta.json", meta)
    return out
