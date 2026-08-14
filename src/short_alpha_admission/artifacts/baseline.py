from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from short_alpha_admission.infrastructure.files import sha256_file


REGISTRY_NAME = "baseline_registry.json"


def _read(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"schema_version": "baseline_registry/1.0", "baselines": {}}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"baseline registry must be an object: {path}")
    payload.setdefault("schema_version", "baseline_registry/1.0")
    payload.setdefault("baselines", {})
    return payload


def _manifest_identity(run_dir: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    return {
        "run_id": manifest.get("run_id", run_dir.name),
        "run_path": str(run_dir.resolve()),
        "manifest_sha256": sha256_file(run_dir / "manifest.json"),
        "git": manifest.get("git", {}),
        "runtime_source_sha256": manifest.get("runtime_source_sha256"),
        "config_sha256": manifest.get("resolved_config", {}).get("config_sha256"),
        "market_data_snapshot_sha256": manifest.get("market_data", {}).get("snapshot_sha256"),
        "primary_scenario": manifest.get("primary_scenario"),
        "periods": manifest.get("periods", {}),
        "strategies": [
            {
                "strategy_id": item.get("strategy_id"),
                "strategy_version": item.get("strategy_version"),
                "card_sha256": item.get("card_sha256"),
            }
            for item in manifest.get("strategies", [])
        ],
    }


def register_baseline(run_dir: Path, registry_path: Path, name: str = "current") -> dict[str, Any]:
    """Register an immutable run identity without copying or modifying the run."""
    run_dir = run_dir.expanduser().resolve()
    manifest_path = run_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"manifest.json is required: {run_dir}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    registry_path = registry_path.expanduser().resolve()
    registry = _read(registry_path)
    record = _manifest_identity(run_dir, manifest)
    record["registered_at"] = datetime.now(timezone.utc).isoformat()
    registry["baselines"][name] = record
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    registry_path.write_text(json.dumps(registry, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    return record


def compare_baseline(run_dir: Path, registry_path: Path, name: str = "current") -> dict[str, Any]:
    """Compare a run against a registered baseline and classify changes."""
    registry = _read(registry_path.expanduser().resolve())
    expected = registry.get("baselines", {}).get(name)
    if not expected:
        raise KeyError(f"baseline is not registered: {name}")
    run_dir = run_dir.expanduser().resolve()
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    actual = _manifest_identity(run_dir, manifest)
    fields = (
        "git", "runtime_source_sha256", "config_sha256", "market_data_snapshot_sha256",
        "primary_scenario", "periods", "strategies",
    )
    changes = {field: {"baseline": expected.get(field), "actual": actual.get(field)}
               for field in fields if expected.get(field) != actual.get(field)}
    return {
        "baseline_name": name,
        "baseline_run_id": expected.get("run_id"),
        "actual_run_id": actual.get("run_id"),
        "manifest_same": expected.get("manifest_sha256") == actual.get("manifest_sha256"),
        "status": "UNCHANGED" if not changes else "CHANGED",
        "changes": changes,
    }
