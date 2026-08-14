#!/usr/bin/env python3
"""Import a local Tushare-shaped data snapshot into this repo's ``data/``.

Since this repository was split out of ``qsearch`` (see
``SOURCE_SPLIT.md``), it no longer has a sibling-repository path to read
market data from -- ``data/`` starts empty and must be populated from an
explicit, fingerprinted source before any admission run or paper session
can execute. This tool performs that one-time (or repeated, idempotent)
import step; it does not fetch anything from Tushare itself (that is
``short-alpha-admission data-refresh`` command's job once a token is configured).

Usage
-----

    python tools/import_data_release.py \\
        --source /path/to/existing/local_tushare/data \\
        --destination /path/to/standalone/data \\
        [--only stock_daily,daily_basic,...] \\
        [--dry-run]

The source directory must contain the canonical aggregate layout the local
provider expects (for example ``stocks/stock_daily_full.parquet``,
``tushare/daily_basic/all_daily_basic.parquet``, ``benchmark/``,
``universe/`` and ``industry_pit/`` -- see
``LOCAL_TUSHARE_PROVIDER.md`` and ``market_data/local_tushare.py``).

After copying, this script does NOT publish a release by itself -- run
``short-alpha-admission data-refresh verify --trade-date <date>`` next to confirm the
copied data actually satisfies a given profile's data contract before
any admission run or paper session references it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
DATA_ROOT = PROJECT / "data"
MANIFEST_DIR = PROJECT / "dependency"
MANIFEST_PATH = MANIFEST_DIR / "data_import_manifest.json"

# Subtrees this project's local provider reads from, relative to the data
# root (see market_data/local_tushare.py). Importing selectively (rather
# than an unscoped tree copy) keeps the manifest meaningful and avoids
# dragging in unrelated files that might live alongside a source cache.
KNOWN_SUBTREES = {
    "stock_daily": "stocks/stock_daily_full.parquet",
    "daily_basic": "tushare/daily_basic/all_daily_basic.parquet",
    "moneyflow": "tushare/moneyflow/moneyflow_full.parquet",
    "stk_limit": "tushare/stk_limit/stk_limit_full.parquet",
    "stock_basic": "tushare/stock_basic/static.parquet",
    "namechange": "tushare/namechange",
    "trade_calendar": "tushare/trade_cal/all.parquet",
    "lhb_detail": "tushare/lhb_detail/lhb_detail_full.parquet",
    "gdhs_daily": "tushare/gdhs_daily_rebuilt.parquet",
    "benchmark_csi1000": "benchmark/benchmark_csi1000.parquet",
    "industry_pit": "industry_pit/sw2021_membership_daily.parquet",
    "universe_csi1000": "universe",
    "option_pcr": "cross_asset/option_pcr.parquet",
    "fina_indicator": "tushare/fina_indicator",
}


@dataclass
class SubtreeResult:
    dataset_id: str
    relative_path: str
    existed_in_source: bool
    file_count: int = 0
    total_bytes: int = 0
    sha256: str = ""
    copied: bool = False
    issues: list[str] = field(default_factory=list)


def _sha256_of_tree(path: Path) -> tuple[str, int, int]:
    """Return (combined_sha256, file_count, total_bytes) for a file or directory.

    The combined hash covers sorted (relative_path, content_sha256) pairs so
    it is stable regardless of filesystem traversal order and changes if
    any single file's content or the file set itself changes.
    """
    if path.is_file():
        files = [path]
        base = path.parent
    else:
        files = sorted(p for p in path.rglob("*") if p.is_file())
        base = path
    combined = hashlib.sha256()
    total_bytes = 0
    for file in files:
        file_hash = hashlib.sha256()
        with file.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                file_hash.update(chunk)
        size = file.stat().st_size
        total_bytes += size
        combined.update(str(file.relative_to(base)).encode())
        combined.update(file_hash.hexdigest().encode())
    return combined.hexdigest(), len(files), total_bytes


def import_subtree(
    source_root: Path, destination_root: Path, dataset_id: str,
    relative_path: str, dry_run: bool,
) -> SubtreeResult:
    source = source_root / relative_path
    dest = destination_root / relative_path
    if not source.exists():
        return SubtreeResult(dataset_id, relative_path, existed_in_source=False,
                              issues=["source_path_missing"])

    if not dry_run:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, dest, dirs_exist_ok=True)
        else:
            shutil.copy2(source, dest)

    fingerprint_target = source if dry_run else dest
    if fingerprint_target.exists():
        digest, count, size = _sha256_of_tree(fingerprint_target)
    else:
        digest, count, size = "", 0, 0

    return SubtreeResult(
        dataset_id=dataset_id, relative_path=relative_path, existed_in_source=True,
        file_count=count, total_bytes=size, sha256=digest, copied=not dry_run,
    )


def run_import(
    source: Path,
    destination: Path,
    only: set[str] | None,
    dry_run: bool,
) -> dict[str, object]:
    if not source.exists():
        raise FileNotFoundError(f"source directory does not exist: {source}")
    source = source.resolve()
    destination = destination.expanduser().resolve()
    if source == destination:
        raise ValueError("source and destination resolve to the same directory")

    targets = {k: v for k, v in KNOWN_SUBTREES.items() if only is None or k in only}
    if only:
        unknown = only - set(KNOWN_SUBTREES)
        if unknown:
            raise KeyError(f"unknown dataset ids in --only: {sorted(unknown)}")

    results = [import_subtree(source, destination, dataset_id, relative_path, dry_run)
               for dataset_id, relative_path in sorted(targets.items())]

    missing = [r.dataset_id for r in results if not r.existed_in_source]
    manifest = {
        "schema_version": "data_import_manifest/1.0",
        "imported_at": datetime.now(timezone.utc).isoformat(),
        "source_root": str(source.resolve()),
        "destination_root": str(destination),
        "dry_run": dry_run,
        "datasets": [
            {
                "dataset_id": r.dataset_id,
                "relative_path": r.relative_path,
                "found_in_source": r.existed_in_source,
                "file_count": r.file_count,
                "total_bytes": r.total_bytes,
                "sha256": r.sha256,
                "copied": r.copied,
                "issues": r.issues,
            }
            for r in results
        ],
        "missing_datasets": missing,
    }
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", required=True, type=Path,
                         help="Path to an existing local-Tushare-shaped data directory")
    parser.add_argument("--destination", type=Path, default=DATA_ROOT,
                         help="Destination data directory (default: project data/)")
    parser.add_argument("--only", help="Comma-separated dataset ids to import (default: all known subtrees)")
    parser.add_argument("--dry-run", action="store_true",
                         help="Compute what would be imported and fingerprint the SOURCE without copying")
    args = parser.parse_args()

    only = set(args.only.split(",")) if args.only else None
    manifest = run_import(args.source, args.destination, only, args.dry_run)

    MANIFEST_DIR.mkdir(parents=True, exist_ok=True)
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"{'[dry-run] would import' if args.dry_run else 'imported'} "
          f"{sum(1 for d in manifest['datasets'] if d['found_in_source'])}/"
          f"{len(manifest['datasets'])} known subtrees")
    if manifest["missing_datasets"]:
        print(f"MISSING from source: {', '.join(manifest['missing_datasets'])}", file=sys.stderr)
    print(f"manifest written to {MANIFEST_PATH}")
    return 1 if manifest["missing_datasets"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
