from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source_tree_hash(root: Path) -> str:
    digest = hashlib.sha256()
    roots = [(Path(root), "")]
    extension_root = Path(root).parent / "extensions" / "src"
    if extension_root.is_dir():
        roots.append((extension_root, "extensions/src"))
    for source_root, prefix in roots:
        for path in sorted(source_root.rglob("*")):
            if path.is_file() and path.suffix in {".py", ".yaml", ".yml"} and "__pycache__" not in path.parts:
                relative = str(path.relative_to(source_root))
                digest.update(f"{prefix}/{relative}".encode())
                digest.update(sha256_file(path).encode())
    return digest.hexdigest()


def computation_source_hash(root: Path) -> str:
    """Hash only code that can change a signal, fill, or accounting result.

    Report/controller edits are deliberately excluded so an operator can
    regenerate presentation artifacts without invalidating a frozen book.
    """
    root = Path(root)
    # The implementation was split into packages during the core/extension
    # migration.  Keep legacy root filenames for old checkouts, but hash the
    # actual computation packages as well; otherwise moving a file would make
    # a changed simulator or review rule invisible to book identity checks.
    direct = {
        "paper.py", "accounting.py", "allocation.py", "execution.py", "schema.py",
        "registry.py", "paper_evidence.py", "paper_ext.py", "config.py", "cards.py", "data.py",
    }
    computation_packages = {
        "artifacts", "config", "contracts", "control", "data", "execution",
        "integrations", "market_data", "paper", "plugins", "refresh", "review",
        "workflows",
    }
    included: list[Path] = []
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root)
        if "__pycache__" in relative.parts:
            continue
        if relative.name in direct or relative.parts[0] in computation_packages | {"strategies"}:
            included.append(path)
    digest = hashlib.sha256()
    for path in included:
        digest.update(str(path.relative_to(root)).encode())
        digest.update(sha256_file(path).encode())
    extension_root = root.parent / "extensions" / "src"
    if extension_root.is_dir():
        for path in sorted(extension_root.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            digest.update(f"extensions/src/{path.relative_to(extension_root)}".encode())
            digest.update(sha256_file(path).encode())
    return digest.hexdigest()


def artifact_hashes(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): sha256_file(path)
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


def prepare_run(output_root: Path, run_id: str) -> tuple[Path, Path]:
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
    """Build a status artifact with both legacy and three-stage fields."""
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
