"""Generic atomic publication primitives."""
from __future__ import annotations

import os
import uuid
from pathlib import Path

from short_alpha_admission.infrastructure.files import fsync_file


def commit_staged_publications(data_root: Path, stage_root: Path) -> None:
    """Promote a fully prepared batch without knowing the vendor layout."""
    staged_files = sorted(stage_root.rglob("*.parquet"))
    for staged in staged_files:
        fsync_file(staged)

    token = f"{os.getpid()}.{uuid.uuid4().hex[:12]}"
    replaced: list[tuple[Path, Path | None]] = []
    try:
        for staged in staged_files:
            target = data_root / staged.relative_to(stage_root)
            target.parent.mkdir(parents=True, exist_ok=True)
            backup: Path | None = None
            if target.exists():
                backup = target.with_name(f".{target.name}.bak.{token}")
                os.replace(target, backup)
            try:
                os.replace(staged, target)
            except BaseException:
                if backup is not None and backup.exists():
                    os.replace(backup, target)
                raise
            replaced.append((target, backup))
    except BaseException:
        for target, backup in reversed(replaced):
            if backup is not None and backup.exists():
                os.replace(backup, target)
            else:
                target.unlink(missing_ok=True)
        raise

    for _, backup in replaced:
        if backup is not None:
            backup.unlink(missing_ok=True)


__all__ = ["commit_staged_publications"]
