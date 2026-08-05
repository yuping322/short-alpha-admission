from __future__ import annotations

from pathlib import Path
from typing import Any

from .discovery import discover, load_catalog


def _catalog(project_root: Path):
    entries = discover("short_alpha_admission.policies", project_root=project_root)
    if not entries:
        raise RuntimeError(
            "no policy extension is installed; install the sibling extensions project "
            "with `pip install -e ./extensions`"
        )
    catalogs = [
        load_catalog(entry, kind="policy", required_methods=("resolve_policy",))
        for entry in entries
    ]
    if len(catalogs) != 1:
        raise RuntimeError("multiple policy catalogs are installed")
    return catalogs[0]


def resolve_policy(policy_id: str, *, project_root: Path) -> Any:
    """Resolve a mutable policy by stable ID through the extension catalog."""
    return _catalog(Path(project_root)).resolve_policy(str(policy_id))


__all__ = ["resolve_policy"]
