"""Fail-closed PIT ST reconstruction from Tushare name-change history."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd

from short_alpha_admission.data import normalize_stock_code
from short_alpha_admission.market_data.contracts import DataContractError


_ST_PATTERN = re.compile(r"ST|\*ST", re.IGNORECASE)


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

    histories: list[pd.DataFrame] = []
    for code in normalized:
        path = _history_path(Path(data_root), code)
        histories.append(_load_history(path, code))

    dates = pd.date_range(start_date, end_date, freq="D")
    date_values = dates.values.astype("datetime64[D]")
    results: list[pd.DataFrame] = []
    for code, history in pd.concat(histories, ignore_index=True).groupby("stock_code", sort=True):
        history = history.sort_values("start_date").reset_index(drop=True)
        for index in range(len(history) - 1):
            next_start = history.loc[index + 1, "start_date"]
            current_end = history.loc[index, "end_date"]
            if pd.isna(current_end) or current_end >= next_start:
                history.loc[index, "end_date"] = next_start - pd.Timedelta(days=1)
        active = history.loc[history["is_st_pit"]].copy()
        if active.empty:
            flags = np.zeros(len(dates), dtype=bool)
        else:
            starts = active["start_date"].values.astype("datetime64[D]").reshape(1, -1)
            ends = active["end_date"].fillna(pd.Timestamp("2100-01-01")).values.astype("datetime64[D]").reshape(1, -1)
            flags = ((date_values[:, None] >= starts) & (date_values[:, None] <= ends)).any(axis=1)
        results.append(pd.DataFrame({
            "stock_code": code,
            "trade_date": dates,
            "is_st_pit": flags,
        }))
    result = pd.concat(results, ignore_index=True)
    return result[columns]


def pit_st_source_paths(data_root: Path, codes: Iterable[str]) -> tuple[Path, ...]:
    normalized = sorted({normalize_stock_code(code) for code in codes})
    return tuple(_history_path(Path(data_root), code) for code in normalized if code)


__all__ = ["build_pit_st_flags", "is_st_name", "pit_st_source_paths"]
