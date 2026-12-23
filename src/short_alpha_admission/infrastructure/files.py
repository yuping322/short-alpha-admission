"""Small, stable filesystem primitives shared by core and extensions."""
from __future__ import annotations

import hashlib
import os
import uuid
from pathlib import Path

import pandas as pd


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fsync_file(path: Path) -> None:
    """Flush file bytes to persistent storage before atomic rename."""
    with path.open("rb") as stream:
        os.fsync(stream.fileno())


def atomic_write_text(path: Path, content: str, *, encoding: str = "utf-8") -> None:
    """Write text to a unique sibling temp file, fsync, and atomically replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:12]}.writing")
    try:
        with temporary.open("w", encoding=encoding) as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def atomic_write_parquet(frame: pd.DataFrame, target: Path) -> None:
    """Write completely before atomically replacing the visible parquet."""
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:12]}.writing")
    try:
        frame.to_parquet(temporary, index=False)
        fsync_file(temporary)
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def atomic_write_csv(
    frame: pd.DataFrame,
    target: Path,
    *,
    index: bool = False,
    encoding: str = "utf-8",
) -> None:
    """Write CSV completely to a sibling temp file, fsync, and atomically replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:12]}.writing")
    try:
        frame.to_csv(temporary, index=index, encoding=encoding)
        fsync_file(temporary)
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


__all__ = ["atomic_write_csv", "atomic_write_parquet", "atomic_write_text", "fsync_file", "sha256_file"]
