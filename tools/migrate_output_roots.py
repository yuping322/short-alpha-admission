#!/usr/bin/env python3
"""Merge legacy project-local outputs into the workspace-owned output root.

The default is a dry run. ``--apply`` only moves files after a manifest/hash
comparison and never deletes a conflicting result; conflicts are quarantined.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path


PROJECT = Path(__file__).resolve().parents[1]
WORKSPACE = PROJECT
CANONICAL = WORKSPACE / "var" / "short_alpha_review"
LEGACY = PROJECT / "output" / "short_alpha_review"


def digest(path: Path) -> str:
    hasher = hashlib.sha256()
    if path.is_file():
        hasher.update(path.name.encode())
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                hasher.update(chunk)
        return hasher.hexdigest()
    for file in sorted(item for item in path.rglob("*") if item.is_file()):
        hasher.update(str(file.relative_to(path)).encode())
        with file.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                hasher.update(chunk)
    return hasher.hexdigest()


def run_directories(root: Path) -> list[Path]:
    if not root.exists():
        return []
    return sorted(path for path in root.iterdir() if path.name != ".staging")


def migrate(*, apply: bool) -> dict:
    report: list[dict] = []
    for source in run_directories(LEGACY):
        kind = source.name
        target = CANONICAL / kind
        sources = [source]
        # Run-like roots contain independently complete subdirectories.  Keep
        # that granularity so one conflicted run never blocks the rest.
        if source.is_dir() and kind in {"runs", "paper", "reviews"}:
            sources = run_directories(source)
        for source in sources:
            target = (CANONICAL / kind / source.name) if kind in {"runs", "paper", "reviews"} else CANONICAL / source.name
            source_hash = digest(source)
            action = "would_move"
            destination = target
            if target.exists():
                if digest(target) == source_hash:
                    action = "duplicate"
                else:
                    destination = CANONICAL / "quarantine" / "legacy_project_output" / kind / f"{source.name}-{source_hash[:8]}"
                    action = "would_quarantine_conflict"
            report.append({
                "kind": kind, "source": str(source), "destination": str(destination),
                "sha256": source_hash, "action": action,
            })
            if apply and action == "would_move":
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(source), str(destination))
            elif apply and action == "would_quarantine_conflict":
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(source), str(destination))

    for staging in sorted(LEGACY.rglob(".staging")):
        if not staging.is_dir():
            continue
        relative = staging.relative_to(LEGACY).parent
        destination = CANONICAL / "quarantine" / "legacy_staging" / relative
        report.append({"kind": "staging", "source": str(staging), "destination": str(destination),
                       "sha256": digest(staging), "action": "would_quarantine_staging"})
        if apply:
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                destination = destination.with_name(f"{destination.name}-{digest(staging)[:8]}")
            shutil.move(str(staging), str(destination))
    manifest = {"schema_version": "output_migration/1.0", "applied": apply, "items": report}
    manifest_path = CANONICAL / "output_migration_manifest.json"
    if apply:
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="move verified legacy directories")
    args = parser.parse_args()
    print(json.dumps(migrate(apply=args.apply), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
