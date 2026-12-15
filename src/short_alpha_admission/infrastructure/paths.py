from __future__ import annotations

"""Explicit project-state paths for generated admission artifacts.

The admission repository is self-contained. Runtime state is deliberately
kept outside tracked source files and can be relocated with ``SAA_STATE_ROOT``.
"""

import os
from pathlib import Path


def workspace_root(project_root: Path) -> Path:
    """Return the resolved admission project root."""
    return project_root.resolve()


def resolve_project_path(project_root: Path, value: str | Path) -> Path:
    """Resolve every user-supplied relative path against ``project_root``."""
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        candidate = workspace_root(project_root) / candidate
    return candidate.resolve()


def canonical_output_root(project_root: Path) -> Path:
    configured = os.environ.get("SAA_STATE_ROOT")
    state_root = Path(configured).expanduser() if configured else workspace_root(project_root) / "var"
    return state_root.resolve() / "short_alpha_review"


def resolve_output_root(project_root: Path, configured: str | Path | None, *, kind: str = "runs") -> Path:
    """Resolve an output root against the workspace, never the current cwd.

    ``configured`` may be an absolute local path for an explicit test or
    recovery run. Relative values are always project-root relative, except
    canonical ``var/short_alpha_review/...`` defaults which honor ``SAA_STATE_ROOT``.
    """
    if configured is None:
        return canonical_output_root(project_root) / kind
    candidate = Path(configured).expanduser()
    if not candidate.is_absolute() and candidate.parts[:2] == ("var", "short_alpha_review"):
        return (canonical_output_root(project_root).joinpath(*candidate.parts[2:])).resolve()
    return resolve_project_path(project_root, configured)


def paper_root(project_root: Path) -> Path:
    return canonical_output_root(project_root) / "paper"


def data_release_root(project_root: Path) -> Path:
    return canonical_output_root(project_root) / "data_refresh"
