"""Small, stable filesystem primitives shared by core and extensions."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pandas as pd


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_parquet(frame: pd.DataFrame, target: Path) -> None:
    """Write completely before atomically replacing the visible parquet."""
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.writing")
    frame.to_parquet(temporary, index=False)
    os.replace(temporary, target)


__all__ = ["atomic_write_parquet", "sha256_file"]
