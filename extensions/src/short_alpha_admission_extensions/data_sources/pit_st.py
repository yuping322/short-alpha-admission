"""Fail-closed PIT ST reconstruction from Tushare name-change history."""
from __future__ import annotations

import logging

from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from short_alpha_admission.data import normalize_stock_code
from short_alpha_admission.market_data.contracts import DataContractError


_ST_PATTERN = re.compile(r"ST|\*ST", re.IGNORECASE)
_CACHE_FILENAME = "pit_st_events.parquet"
_CACHE_VERSION = "1"
_META_SIGNATURE_KEY = b"pit_st_source_signature"
_META_VERSION_KEY = b"pit_st_cache_version"
_OPEN_END_SENTINEL = np.datetime64("2100-01-01", "D")
_MAX_IN_PROCESS_ENTRIES = 16

# In-process cache keyed by (resolved_data_root, source_signature) ->
# (valid_codes, st_intervals) where st_intervals maps stock_code -> (starts_d64, ends_d64).
_EVENTS_CACHE: dict[
    tuple[str, tuple[int, int, int, int]],
    tuple[frozenset[str], dict[str, tuple[np.ndarray, np.ndarray]]],
] = {}


def is_st_name(name: str) -> bool:
    return bool(_ST_PATTERN.search(str(name)))


def _history_path(data_root: Path, stock_code: str) -> Path:
    exchange, digits = stock_code.split(".", 1)
    return data_root / "tushare" / "namechange" / f"{exchange}_{digits}.parquet"


def _load_history(path: Path, stock_code: str) -> pd.DataFrame:
    if not path.is_file():
        raise FileNotFoundError(f"PIT name-change history is missing for {stock_code}: {path}")
    frame = pd.read_parquet(path)
    required = {"name", "start_date", "end_date", "ann_date"}
    missing = sorted(required - set(frame.columns))
    if frame.empty or missing:
        raise DataContractError(
            f"PIT name-change history is invalid for {stock_code}: "
            f"rows={len(frame)}, missing_columns={missing}"
        )
    frame = frame.copy()
    frame["stock_code"] = stock_code
    frame["start_date"] = pd.to_datetime(frame["start_date"], errors="coerce")
    frame["end_date"] = pd.to_datetime(frame["end_date"], errors="coerce")
    frame["ann_date"] = pd.to_datetime(frame["ann_date"], errors="coerce")
    if frame["start_date"].isna().any():
        raise DataContractError(f"PIT name-change history has an invalid start_date: {path}")
    # Legacy vendor rows can omit ann_date.  The exchange-effective start date
    # is the conservative first usable date for an ST/name flag.
    frame["ann_date"] = frame["ann_date"].fillna(frame["start_date"])
    if frame["ann_date"].gt(frame["start_date"]).any():
        raise DataContractError(f"PIT name-change history has an invalid ann_date: {path}")
    invalid_end = frame["end_date"].notna() & frame["end_date"].lt(frame["start_date"])
    if invalid_end.any():
        raise DataContractError(f"PIT name-change history has an invalid interval: {path}")
    if frame.duplicated(["stock_code", "start_date", "name"]).any():
        raise DataContractError(f"PIT name-change history has duplicate intervals: {path}")
    frame["is_st_pit"] = frame["name"].map(is_st_name)
    return frame[["stock_code", "start_date", "end_date", "is_st_pit"]]


def _clamp_consecutive_intervals(history: pd.DataFrame) -> pd.DataFrame:
    """Clamp overlapping or open end_date against the next interval's start_date."""
    if len(history) <= 1:
        return history
    ordered = history.sort_values("start_date").reset_index(drop=True)
    starts = ordered["start_date"].to_numpy(dtype="datetime64[ns]")
    ends = ordered["end_date"].to_numpy(dtype="datetime64[ns]").copy()
    one_day = np.timedelta64(1, "D")
    for idx in range(len(ordered) - 1):
        next_start = starts[idx + 1]
        cur_end = ends[idx]
        if np.isnat(cur_end) or cur_end >= next_start:
            ends[idx] = next_start - one_day
    ordered["end_date"] = pd.to_datetime(ends)
    return ordered


def _namechange_signature(namechange_dir: Path) -> tuple[int, int, int, int] | None:
    """Compute a fast (file_count, max_mtime_ns, total_size, dir_mtime_ns) signature."""
    if not namechange_dir.is_dir():
        return None
    try:
        dir_mtime_ns = namechange_dir.stat().st_mtime_ns
        count = 0
        max_mtime_ns = 0
        total_size = 0
        with os.scandir(namechange_dir) as entries:
            for entry in entries:
                if not entry.name.endswith(".parquet") or not entry.is_file():
                    continue
                stat = entry.stat()
                count += 1
                if stat.st_mtime_ns > max_mtime_ns:
                    max_mtime_ns = stat.st_mtime_ns
                total_size += stat.st_size
        return (count, max_mtime_ns, total_size, dir_mtime_ns)
    except OSError:
        return None


def _cache_path(data_root: Path) -> Path:
    return Path(data_root) / _CACHE_FILENAME


def _index_events_frame(
    events: pd.DataFrame,
) -> tuple[frozenset[str], dict[str, tuple[np.ndarray, np.ndarray]]]:
    """Convert consolidated events DataFrame to (valid_codes, st_intervals)."""
    if events.empty:
        return frozenset(), {}
    valid_codes = frozenset(events["stock_code"].astype(str).unique())
    active = events.loc[events["is_st_pit"].astype(bool)]
    st_intervals: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    if not active.empty:
        starts_all = active["start_date"].to_numpy(dtype="datetime64[D]")
        ends_raw = active["end_date"].to_numpy(dtype="datetime64[D]")
        ends_all = np.where(np.isnat(ends_raw), _OPEN_END_SENTINEL, ends_raw)
        codes_arr = active["stock_code"].to_numpy(dtype=object)
        # Group indices by stock_code in a single pass
        order = np.argsort(codes_arr, kind="mergesort")
        codes_sorted = codes_arr[order]
        starts_sorted = starts_all[order]
        ends_sorted = ends_all[order]
        boundaries = np.flatnonzero(codes_sorted[1:] != codes_sorted[:-1]) + 1
        split_starts = np.concatenate(([0], boundaries))
        split_ends = np.concatenate((boundaries, [len(codes_sorted)]))
        for lo, hi in zip(split_starts, split_ends):
            st_intervals[str(codes_sorted[lo])] = (starts_sorted[lo:hi], ends_sorted[lo:hi])
    return valid_codes, st_intervals


def _read_disk_cache(
    cache_file: Path,
    expected_signature: tuple[int, int, int, int],
) -> pd.DataFrame | None:
    """Return consolidated events DataFrame if disk cache matches signature."""
    if not cache_file.is_file():
        return None
    try:
        schema = pq.read_schema(cache_file)
        meta = schema.metadata or {}
        if meta.get(_META_VERSION_KEY) != _CACHE_VERSION.encode("utf-8"):
            return None
        raw_sig = meta.get(_META_SIGNATURE_KEY)
        if not raw_sig or tuple(json.loads(raw_sig.decode("utf-8"))) != expected_signature:
            return None
        frame = pd.read_parquet(cache_file)
        required = {"stock_code", "start_date", "end_date", "is_st_pit"}
        if not required.issubset(frame.columns):
            return None
        return frame
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError, pa.ArrowException):
        return None


def _write_disk_cache(
    cache_file: Path,
    events: pd.DataFrame,
    signature: tuple[int, int, int, int],
) -> None:
    """Atomically write consolidated events parquet with source signature metadata."""
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        table = pa.Table.from_pandas(events, preserve_index=False)
        existing_meta = dict(table.schema.metadata or {})
        existing_meta[_META_SIGNATURE_KEY] = json.dumps(list(signature), allow_nan=False).encode("utf-8")
        existing_meta[_META_VERSION_KEY] = _CACHE_VERSION.encode("utf-8")
        table = table.replace_schema_metadata(existing_meta)
        tmp_path = cache_file.with_name(f".{cache_file.name}.tmp.{os.getpid()}")
        pq.write_table(table, tmp_path, compression="snappy")
        os.replace(tmp_path, cache_file)
    except OSError:
        # Read-only data root or concurrent writer: still keep in-process cache.
        pass


def _read_raw_namechange_file(entry_path: Path) -> tuple[str, list, list, list, list] | None:
    stem = entry_path.stem
    if "_" not in stem:
        return None
    code = normalize_stock_code(stem.replace("_", ".", 1))
    if not code:
        return None
    try:
        table = pq.read_table(entry_path, columns=["name", "start_date", "end_date", "ann_date"])
        if table.num_rows == 0:
            return None
        data = table.to_pydict()
        return (code, data["name"], data["start_date"], data["end_date"], data["ann_date"])
    except (OSError, ValueError, KeyError, pa.ArrowException) as exc:
        logging.getLogger(__name__).warning(
            "PIT ST namechange file invalid/skipped (%s): %s: %s",
            entry_path.name, type(exc).__name__, exc,
        )
        # Leave invalid/incomplete files out of the consolidated cache so any
        # explicit request for that stock falls back to _load_history() and fails closed.
        return None


def _build_consolidated_events(namechange_dir: Path) -> pd.DataFrame:
    files = sorted(namechange_dir.glob("*.parquet"))
    columns = ["stock_code", "start_date", "end_date", "is_st_pit"]
    if not files:
        return pd.DataFrame(columns=columns)
    rows_code: list[str] = []
    rows_name: list[object] = []
    rows_start: list[object] = []
    rows_end: list[object] = []
    rows_ann: list[object] = []
    if len(files) >= 64:
        workers = min(8, os.cpu_count() or 4)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = pool.map(_read_raw_namechange_file, files)
            for res in results:
                if res is not None:
                    code, names, starts, ends, anns = res
                    rows_code.extend([code] * len(names))
                    rows_name.extend(names)
                    rows_start.extend(starts)
                    rows_end.extend(ends)
                    rows_ann.extend(anns)
    else:
        for path in files:
            res = _read_raw_namechange_file(path)
            if res is not None:
                code, names, starts, ends, anns = res
                rows_code.extend([code] * len(names))
                rows_name.extend(names)
                rows_start.extend(starts)
                rows_end.extend(ends)
                rows_ann.extend(anns)
    if not rows_code:
        return pd.DataFrame(columns=columns)

    frame = pd.DataFrame({
        "stock_code": rows_code,
        "name": rows_name,
        "start_date": pd.to_datetime(rows_start, errors="coerce"),
        "end_date": pd.to_datetime(rows_end, errors="coerce"),
        "ann_date": pd.to_datetime(rows_ann, errors="coerce"),
    })
    ann_filled = frame["ann_date"].fillna(frame["start_date"])
    invalid_row = (
        frame["start_date"].isna()
        | ann_filled.gt(frame["start_date"])
        | (frame["end_date"].notna() & frame["end_date"].lt(frame["start_date"]))
        | frame.duplicated(["stock_code", "start_date", "name"], keep=False)
    )
    if invalid_row.any():
        bad_codes = set(frame.loc[invalid_row, "stock_code"])
        frame = frame.loc[~frame["stock_code"].isin(bad_codes)].copy()
    if frame.empty:
        return pd.DataFrame(columns=columns)

    frame["is_st_pit"] = frame["name"].map(is_st_name).astype(bool)
    frame = frame.sort_values(["stock_code", "start_date"], kind="mergesort").reset_index(drop=True)
    same_stock = frame["stock_code"].eq(frame["stock_code"].shift(-1))
    next_start = frame["start_date"].shift(-1)
    need_clamp = same_stock & (frame["end_date"].isna() | frame["end_date"].ge(next_start))
    if need_clamp.any():
        frame.loc[need_clamp, "end_date"] = next_start.loc[need_clamp] - pd.Timedelta(days=1)
    frame["stock_code"] = frame["stock_code"].astype(str)
    return frame[columns]


def _load_consolidated_index(
    data_root: Path,
) -> tuple[frozenset[str], dict[str, tuple[np.ndarray, np.ndarray]]] | None:
    """Return (valid_codes, st_intervals) from memory or disk cache, rebuilding if stale."""
    resolved = Path(data_root).resolve()
    namechange_dir = resolved / "tushare" / "namechange"
    signature = _namechange_signature(namechange_dir)
    if signature is None:
        return None
    cache_key = (str(resolved), signature)
    cached = _EVENTS_CACHE.get(cache_key)
    if cached is not None:
        return cached

    cache_file = _cache_path(resolved)
    events = _read_disk_cache(cache_file, signature)
    if events is None:
        events = _build_consolidated_events(namechange_dir)
        _write_disk_cache(cache_file, events, signature)

    indexed = _index_events_frame(events)
    if len(_EVENTS_CACHE) >= _MAX_IN_PROCESS_ENTRIES:
        oldest_key = next(iter(_EVENTS_CACHE))
        _EVENTS_CACHE.pop(oldest_key, None)
    _EVENTS_CACHE[cache_key] = indexed
    return indexed


def clear_pit_st_cache() -> None:
    """Clear the in-process PIT ST cache (primarily for testing)."""
    _EVENTS_CACHE.clear()


def build_pit_st_flags(
    data_root: Path,
    codes: Iterable[str],
    *,
    start: str | None,
    end: str | None,
) -> pd.DataFrame:
    """Build daily PIT flags and return every source path used.

    A complete explicit date range and name-change history for every requested
    security are required. Missing or malformed inputs are never replaced with
    the current static security name.
    """
    if not start or not end:
        raise ValueError("st_flags_pit requires explicit start and end dates")
    start_date = pd.Timestamp(start)
    end_date = pd.Timestamp(end)
    if start_date > end_date:
        raise ValueError(f"invalid st_flags_pit date range: {start} > {end}")
    normalized = sorted({normalize_stock_code(code) for code in codes})
    normalized = [code for code in normalized if code]
    columns = ["stock_code", "trade_date", "is_st_pit"]
    if not normalized:
        return pd.DataFrame(columns=columns)

    root_path = Path(data_root)
    indexed = _load_consolidated_index(root_path)
    if indexed is None:
        # Directory missing -> fail closed on the first requested code with the exact error.
        first_code = normalized[0]
        _load_history(_history_path(root_path, first_code), first_code)
        return pd.DataFrame(columns=columns)

    valid_codes, st_intervals = indexed
    missing_or_invalid = [code for code in normalized if code not in valid_codes]
    extra_intervals: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for code in missing_or_invalid:
        # Fail closed with exact FileNotFoundError / DataContractError, or load
        # if a valid file wasn't in the consolidated index.
        history = _clamp_consecutive_intervals(_load_history(_history_path(root_path, code), code))
        active = history.loc[history["is_st_pit"]]
        if not active.empty:
            starts = active["start_date"].to_numpy(dtype="datetime64[D]")
            ends_raw = active["end_date"].to_numpy(dtype="datetime64[D]")
            ends = np.where(np.isnat(ends_raw), _OPEN_END_SENTINEL, ends_raw)
            extra_intervals[code] = (starts, ends)

    dates = pd.date_range(start_date, end_date, freq="D")
    date_values = dates.values.astype("datetime64[D]")
    n_dates = len(dates)
    n_codes = len(normalized)
    flag_matrix = np.zeros((n_codes, n_dates), dtype=bool)
    for idx, code in enumerate(normalized):
        intervals = st_intervals.get(code)
        if intervals is None and extra_intervals:
            intervals = extra_intervals.get(code)
        if intervals is not None:
            starts, ends = intervals
            flag_matrix[idx] = (
                (date_values[:, None] >= starts[None, :])
                & (date_values[:, None] <= ends[None, :])
            ).any(axis=1)

    return pd.DataFrame({
        "stock_code": np.repeat(normalized, n_dates),
        "trade_date": np.tile(dates.values, n_codes),
        "is_st_pit": flag_matrix.ravel(),
    })[columns]


def pit_st_source_paths(data_root: Path, codes: Iterable[str]) -> tuple[Path, ...]:
    normalized = sorted({normalize_stock_code(code) for code in codes})
    return tuple(_history_path(Path(data_root), code) for code in normalized if code)


__all__ = ["build_pit_st_flags", "clear_pit_st_cache", "is_st_name", "pit_st_source_paths"]
