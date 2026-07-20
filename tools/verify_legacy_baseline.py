#!/usr/bin/env python3
"""Verify a frozen legacy baseline and all recorded content hashes."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
ANALYSIS_V2_ROOT = Path(os.environ.get("SAA_ANALYSIS_V2_ROOT", ROOT / "vendor" / "analysis_v2"))
DEFAULT_BASELINE = (
    ROOT
    / "var"
    / "short_alpha_review"
    / "runs"
    / "legacy_baseline_20260712"
)
CHUNK_SIZE = 4 * 1024 * 1024


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_input(record: dict[str, Any]) -> Path:
    if record["scope"] == "qsearch":
        return ROOT / record["path"]
    if record["scope"] == "analysis_v2":
        return ANALYSIS_V2_ROOT / record["path"]
    return Path(record["path"])


def verify_input(record: dict[str, Any]) -> str | None:
    path = resolve_input(record)
    if not path.exists():
        return f"missing input: {path}"
    stat = path.stat()
    if stat.st_size != record["size"]:
        return f"input size changed: {path}"
    if sha256_file(path) != record["sha256"]:
        return f"input content changed: {path}"
    return None


def verify(baseline: Path, workers: int, verify_inputs: bool) -> list[str]:
    errors: list[str] = []
    manifest_path = baseline / "manifest.json"
    sidecar_path = baseline / "manifest.sha256"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected_manifest_hash = sidecar_path.read_text(encoding="utf-8").split()[0]
    if sha256_file(manifest_path) != expected_manifest_hash:
        errors.append("manifest sha256 mismatch")

    config = manifest["configuration"]
    if hashlib.sha256(canonical_json(config["values"])).hexdigest() != config["sha256"]:
        errors.append("configuration sha256 mismatch")

    inventory_path = baseline / manifest["inputs"]["inventory_path"]
    if sha256_file(inventory_path) != manifest["inputs"]["inventory_sha256"]:
        errors.append("input inventory file sha256 mismatch")
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    aggregate = hashlib.sha256(canonical_json(inventory["files"])).hexdigest()
    if aggregate != inventory["aggregate_sha256"] or aggregate != manifest["inputs"]["aggregate_sha256"]:
        errors.append("input inventory aggregate sha256 mismatch")

    if verify_inputs:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            for error in executor.map(verify_input, inventory["files"]):
                if error:
                    errors.append(error)
        for missing in inventory["missing_expected_files"]:
            if resolve_input(missing).exists():
                errors.append(f"previously missing input now exists: {resolve_input(missing)}")

    output_records = manifest["outputs"]["files"]
    for record in output_records:
        path = baseline / record["path"]
        if not path.exists():
            errors.append(f"missing output: {path.name}")
        elif path.stat().st_size != record["size"]:
            errors.append(f"output size changed: {path.name}")
        elif sha256_file(path) != record["sha256"]:
            errors.append(f"output content changed: {path.name}")
    output_aggregate = hashlib.sha256(canonical_json(output_records)).hexdigest()
    if output_aggregate != manifest["outputs"]["aggregate_sha256"]:
        errors.append("output aggregate sha256 mismatch")

    wheel = ROOT / manifest["analysis_v2"]["wheel_path"]
    if sha256_file(wheel) != manifest["analysis_v2"]["wheel_sha256"]:
        errors.append("analysis_v2 wheel sha256 mismatch")

    if baseline.stat().st_mode & 0o222:
        errors.append("baseline directory is writable")
    for path in baseline.iterdir():
        if path.is_file() and path.stat().st_mode & 0o222:
            errors.append(f"baseline artifact is writable: {path.name}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", nargs="?", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--skip-input-content", action="store_true")
    args = parser.parse_args()
    errors = verify(args.baseline.resolve(), args.workers, not args.skip_input_content)
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1
    print(f"verified: {args.baseline.resolve()}")
    print("manifest, configuration, inputs, outputs, wheel, and permissions are valid")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
