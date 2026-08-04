from __future__ import annotations

"""Explicit project-state paths for generated admission artifacts.

The admission repository is self-contained. Runtime state is deliberately
kept outside tracked source files and can be relocated with ``SAA_STATE_ROOT``.
"""

import os
from importlib import resources
from pathlib import Path


def workspace_root(project_root: Path) -> Path:
    """Return the admission project root (kept for compatibility)."""
    return project_root.resolve()


def canonical_output_root(project_root: Path) -> Path:
    configured = os.environ.get("SAA_STATE_ROOT")
    state_root = Path(configured).expanduser() if configured else workspace_root(project_root) / "var"
    return state_root.resolve() / "short_alpha_review"


def resolve_output_root(project_root: Path, configured: str | Path | None, *, kind: str = "runs") -> Path:
    """Resolve an output root against the workspace, never the current cwd.

    ``configured`` may be an absolute local path for an explicit test or
    recovery run. Relative values are always project-root relative.
    """
    if configured is None:
        return canonical_output_root(project_root) / kind
    candidate = Path(configured).expanduser()
    if not candidate.is_absolute():
        candidate = workspace_root(project_root) / candidate
    return candidate.resolve()


def paper_root(project_root: Path) -> Path:
    return canonical_output_root(project_root) / "paper"


def data_release_root(project_root: Path) -> Path:
    return canonical_output_root(project_root) / "data_refresh"


def extension_resources_root(project_root: Path) -> Path:
    """Return the mutable extension resource tree for a source checkout.

    ``SAA_EXTENSIONS_ROOT`` allows a separately checked-out or deployed
    extension project to be used without modifying the stable core.
    """
    configured = os.environ.get("SAA_EXTENSIONS_ROOT")
    if configured:
        configured_root = Path(configured).expanduser().resolve()
        candidate = configured_root / "resources"
        return candidate if candidate.is_dir() else configured_root
    project_root = Path(project_root)
    candidate = project_root / "extensions" / "resources"
    if candidate.is_dir():
        return candidate
    # A wheel installation puts the extension resources inside the extension
    # package rather than beside the core checkout.  This lookup is optional:
    # a core-only installation remains importable and simply falls back to its
    # project root when no extension is installed.
    try:
        packaged = resources.files("short_alpha_admission_extensions") / "resources"
        if packaged.is_dir():
            return Path(packaged)
    except (ImportError, ModuleNotFoundError, TypeError, OSError):
        pass
    return project_root


def extension_resource(project_root: Path, *parts: str) -> Path:
    """Resolve a strategy/data-source resource outside the stable core."""
    root = extension_resources_root(project_root)
    candidate = root.joinpath(*parts)
    return candidate if candidate.exists() or root != Path(project_root) else Path(project_root).joinpath(*parts)
