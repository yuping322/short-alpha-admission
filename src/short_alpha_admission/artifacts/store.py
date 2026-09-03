from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from short_alpha_admission.infrastructure.files import sha256_file as _sha256_file

def source_tree_hash(root: Path) -> str:
    """Hash the installed core package, independent of checkout layout."""
    digest = hashlib.sha256()
    del root
    package_root = Path(__file__).resolve().parents[1]
    for path in sorted(package_root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        digest.update(f"short_alpha_admission/{path.relative_to(package_root)}".encode())
        digest.update(_sha256_file(path).encode())
    return digest.hexdigest()


def computation_source_hash(root: Path) -> str:
    """Hash only code that can change a signal, fill, or accounting result.

    Report/controller edits are deliberately excluded so an operator can
    regenerate presentation artifacts without invalidating a frozen book.
    """
    del root
    computation_packages = {
        "artifacts", "config", "contracts", "control", "data", "execution",
        "market_data", "paper", "plugins", "refresh", "review",
        "workflows",
    }
    included: list[Path] = []
    core_root = Path(__file__).resolve().parents[1]
    for path in sorted(core_root.rglob("*.py")):
        relative = path.relative_to(core_root)
        if "__pycache__" in relative.parts:
            continue
        if relative.parts[0] in computation_packages:
            included.append(path)
    digest = hashlib.sha256()
    for path in included:
        digest.update(f"short_alpha_admission/{path.relative_to(core_root)}".encode())
        digest.update(_sha256_file(path).encode())
    return digest.hexdigest()


def artifact_hashes(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): _sha256_file(path)
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.name != "manifest.json"
        and "__pycache__" not in path.parts
    }


def git_state(root: Path) -> dict[str, Any]:
    try:
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
        dirty = bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=root, text=True).strip())
    except Exception:
        sha, dirty = "unknown", True
    return {"git_sha": sha, "git_dirty": dirty}


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.writing")
    temporary.write_text(json.dumps(payload, indent=2, default=str, sort_keys=True), encoding="utf-8")
    os.replace(temporary, path)


def validate_run_id(run_id: str) -> str:
    run_id = str(run_id)
    run_component = Path(run_id)
    if (
        not run_id
        or run_component.is_absolute()
        or run_component.parts != (run_id,)
        or run_id in {".", ".."}
        or "/" in run_id
        or "\\" in run_id
    ):
        raise ValueError("run_id must be a single relative path component")
    return run_id


def prepare_run(output_root: Path, run_id: str) -> tuple[Path, Path]:
    run_id = validate_run_id(run_id)
    output_root = Path(output_root).expanduser().resolve()
    final = output_root / run_id
    staging = output_root / ".staging" / run_id
    if final.exists() or staging.exists():
        raise FileExistsError(f"run already exists: {run_id}")
    staging.mkdir(parents=True, exist_ok=False)
    return staging, final


def publish_run(staging: Path, final: Path) -> None:
    final.parent.mkdir(parents=True, exist_ok=True)
    os.replace(staging, final)


def run_status(
    run_id: str,
    status: str,
    *,
    errors: list[str] | None = None,
    preflight_status: str | None = None,
    run_status_value: str | None = None,
    review_decision: str | None = None,
    overall_status: str | None = None,
) -> dict[str, Any]:
    """Build the canonical three-stage status artifact."""
    payload = {
        "schema_version": "run_status/1.1", "run_id": run_id, "status": status,
        "created_at": datetime.now(timezone.utc).isoformat(), "errors": errors or [],
    }
    if preflight_status is not None:
        payload["preflight_status"] = preflight_status
    if run_status_value is not None:
        payload["run_status"] = run_status_value
    if review_decision is not None:
        payload["review_decision"] = review_decision
    if overall_status is not None:
        payload["overall_status"] = overall_status
    return payload
