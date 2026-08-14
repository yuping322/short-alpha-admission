"""Generic atomic publication primitives."""
from __future__ import annotations

from pathlib import Path

import os


def commit_staged_publications(data_root: Path, stage_root: Path) -> None:
    """Promote a fully prepared batch without knowing the vendor layout."""
    for staged in sorted(stage_root.rglob("*.parquet")):
        target = data_root / staged.relative_to(stage_root)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staged, target)


__all__ = ["commit_staged_publications"]
