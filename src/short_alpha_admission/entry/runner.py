"""Public Python entry point for the admission workflow."""

import json
from pathlib import Path

from ..workflows.admission import run_registered


def exit_code_for_run(run_dir: Path) -> int:
    """Translate the three-stage receipt into a stable process exit code."""
    manifest = json.loads((Path(run_dir) / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("preflight_status") == "BLOCKED":
        return 2
    if manifest.get("run_status") == "FAILED":
        return 3
    if manifest.get("review_decision") == "NO_DECISION":
        return 4
    return 0


__all__ = ["exit_code_for_run", "run_registered"]
