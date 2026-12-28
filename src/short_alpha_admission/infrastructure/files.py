"""Small, stable filesystem, numeric, and JSON primitives shared by core and extensions."""
from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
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


def safe_float(value: object, default: float = 0.0) -> float:
    """Convert *value* to a finite float, falling back to *default* for None/NaN/Inf/invalid."""
    if value is None or isinstance(value, bool):
        return default
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return num if math.isfinite(num) else default


def safe_int(value: object, default: int = 0) -> int:
    """Convert *value* to an int safely, falling back to *default* for None/NaN/Inf/invalid."""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return int(round(num)) if math.isfinite(num) else default


def sanitize_json_value(value: object) -> object:
    """Recursively replace non-finite floats (NaN/Inf/-Inf) with None for RFC 8259 JSON."""
    if isinstance(value, bool) or value is None or isinstance(value, (str, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: sanitize_json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize_json_value(v) for v in value]
    if isinstance(value, pd.DataFrame):
        return sanitize_json_value(value.to_dict(orient="records"))
    if isinstance(value, (pd.Series, pd.Index)):
        return sanitize_json_value(value.tolist())
    ndim = getattr(value, "ndim", None)
    tolist_fn = getattr(value, "tolist", None)
    if isinstance(ndim, int) and ndim > 0 and callable(tolist_fn):
        return sanitize_json_value(tolist_fn())
    # Handle numpy scalars / pandas NA without importing numpy at module import time
    item_fn = getattr(value, "item", None)
    if callable(item_fn):
        try:
            scalar = item_fn()
            if isinstance(scalar, float):
                return scalar if math.isfinite(scalar) else None
            if isinstance(scalar, (bool, int, str)) or scalar is None:
                return scalar
        except (TypeError, ValueError):
            scalar = value
    try:
        na_val = pd.isna(value)  # type: ignore[arg-type]
        if isinstance(na_val, bool) and na_val:
            return None
        if hasattr(na_val, "item") and bool(na_val.item()):
            return None
    except (TypeError, ValueError):
        pass
    return value


def canonical_json_dumps(
    payload: object,
    *,
    indent: int | None = None,
    sort_keys: bool = True,
    ensure_ascii: bool = False,
    separators: tuple[str, str] | None = None,
    default: Callable[[object], object] | None = None,
    sanitize_non_finite: bool = False,
) -> str:
    """Serialize *payload* to strict RFC 8259 JSON (``allow_nan=False``)."""
    data = sanitize_json_value(payload) if sanitize_non_finite else payload
    return json.dumps(
        data,
        indent=indent,
        sort_keys=sort_keys,
        ensure_ascii=ensure_ascii,
        separators=separators,
        default=default,
        allow_nan=False,
    )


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


def atomic_write_json(
    path: Path,
    payload: object,
    *,
    indent: int | None = 2,
    sort_keys: bool = True,
    ensure_ascii: bool = False,
    default: Callable[[object], object] | None = None,
    sanitize_non_finite: bool = False,
) -> None:
    """Atomically write strict RFC 8259 JSON (``allow_nan=False``)."""
    text = canonical_json_dumps(
        payload,
        indent=indent,
        sort_keys=sort_keys,
        ensure_ascii=ensure_ascii,
        default=default,
        sanitize_non_finite=sanitize_non_finite,
    )
    atomic_write_text(path, text, encoding="utf-8")


def read_json_dict(path: Path, *, default: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read a JSON object from *path*, guarding against corrupt or non-dict payloads."""
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        if default is not None:
            return dict(default)
        raise
    if not isinstance(parsed, dict):
        if default is not None:
            return dict(default)
        raise ValueError(f"Expected JSON object in {path}, got {type(parsed).__name__}")
    return parsed


def _reject_non_finite_inf(frame: pd.DataFrame, target: Path) -> None:
    """Fail closed if any numeric or object column in *frame* contains +inf or -inf."""
    if frame.empty:
        return
    bad_cols: list[str] = []
    num_df = frame.select_dtypes(include=[np.number])
    for col in num_df.columns:
        arr = num_df[col].to_numpy(dtype=float, na_value=np.nan)
        if np.isinf(arr).any():
            bad_cols.append(str(col))
    obj_df = frame.select_dtypes(include=["object"])
    for col in obj_df.columns:
        if any(isinstance(v, (float, np.floating)) and math.isinf(float(v)) for v in obj_df[col].tolist()):
            bad_cols.append(str(col))
    if bad_cols:
        raise ValueError(
            f"Refusing to persist non-finite (+/-inf) values to {target.name} in columns: {bad_cols}"
        )


def atomic_copy_file(src: Path, dst: Path) -> None:
    """Copy *src* to a unique sibling temp file, fsync, and atomically replace *dst*."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    temporary = dst.with_name(f".{dst.name}.{os.getpid()}.{uuid.uuid4().hex[:12]}.writing")
    try:
        shutil.copyfile(src, temporary)
        fsync_file(temporary)
        os.replace(temporary, dst)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def atomic_write_parquet(frame: pd.DataFrame, target: Path) -> None:
    """Write completely before atomically replacing the visible parquet."""
    _reject_non_finite_inf(frame, target)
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
    _reject_non_finite_inf(frame, target)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:12]}.writing")
    try:
        frame.to_csv(temporary, index=index, encoding=encoding)
        fsync_file(temporary)
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


__all__ = [
    "atomic_copy_file",
    "atomic_write_csv",
    "atomic_write_json",
    "atomic_write_parquet",
    "atomic_write_text",
    "canonical_json_dumps",
    "fsync_file",
    "read_json_dict",
    "safe_float",
    "safe_int",
    "sanitize_json_value",
    "sha256_file",
]
