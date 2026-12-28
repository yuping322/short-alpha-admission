"""Single source of truth (SSOT) for timezone and trade-date normalization."""
from __future__ import annotations

import math
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def shanghai_now() -> datetime:
    """Return the current timezone-aware timestamp in Asia/Shanghai."""
    return datetime.now(SHANGHAI_TZ)


def shanghai_today() -> date:
    """Return today's calendar date in Asia/Shanghai."""
    return shanghai_now().date()


def shanghai_today_iso() -> str:
    """Return today's calendar date in Asia/Shanghai as YYYY-MM-DD."""
    return shanghai_today().isoformat()


def utc_now() -> datetime:
    """Return the current timezone-aware timestamp in UTC."""
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return utc_now().isoformat()


def parse_trade_date(value: object) -> str:
    """Parse *value* into canonical YYYY-MM-DD, failing closed on invalid input."""
    if value is None or isinstance(value, bool):
        raise ValueError(f"Invalid trade_date: {value!r}")
    # Check pd.isna before datetime because pd.NaT is a subclass of datetime.
    try:
        if bool(pd.isna(value)):
            raise ValueError(f"Invalid trade_date: {value!r}")
    except (TypeError, ValueError) as exc:
        if isinstance(exc, ValueError) and str(exc).startswith("Invalid trade_date:"):
            raise
    if isinstance(value, (int, np.integer)):
        text = str(int(value))
        if len(text) != 8:
            raise ValueError(f"Invalid numeric trade_date (expected 8-digit YYYYMMDD): {value!r}")
        parsed = pd.to_datetime(text, format="%Y%m%d", errors="coerce")
        if pd.isna(parsed):
            raise ValueError(f"Invalid trade_date: {value!r}")
        return pd.Timestamp(parsed).date().isoformat()
    if isinstance(value, (float, np.floating)):
        fv = float(value)
        if not math.isfinite(fv) or not fv.is_integer():
            raise ValueError(f"Invalid numeric trade_date: {value!r}")
        text = str(int(fv))
        if len(text) != 8:
            raise ValueError(f"Invalid numeric trade_date (expected 8-digit YYYYMMDD): {value!r}")
        parsed = pd.to_datetime(text, format="%Y%m%d", errors="coerce")
        if pd.isna(parsed):
            raise ValueError(f"Invalid trade_date: {value!r}")
        return pd.Timestamp(parsed).date().isoformat()
    if isinstance(value, datetime):
        dt = value.astimezone(SHANGHAI_TZ) if value.tzinfo is not None else value
        return dt.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if not text:
        raise ValueError("Invalid trade_date: empty string")
    if len(text) == 8 and text.isdigit():
        parsed = pd.to_datetime(text, format="%Y%m%d", errors="coerce")
    else:
        parsed = pd.to_datetime(text, errors="coerce")
    if pd.isna(parsed):
        raise ValueError(f"Invalid trade_date: {value!r}")
    ts = pd.Timestamp(parsed)
    if ts.tzinfo is not None:
        ts = ts.tz_convert(SHANGHAI_TZ)
    return ts.date().isoformat()


def normalize_trade_date_series(series: pd.Series) -> pd.Series:
    """Normalize a pandas Series of dates into tz-naive midnight datetime64[ns]."""
    if series.empty:
        return pd.Series(pd.NaT, index=series.index, dtype="datetime64[ns]")
    if pd.api.types.is_datetime64_any_dtype(series.dtype):
        parsed = series
    elif pd.api.types.is_numeric_dtype(series.dtype):
        # Prevent 8-digit YYYYMMDD integers/floats from being interpreted as epoch nanoseconds.
        num = pd.to_numeric(series, errors="coerce")
        as_str = pd.Series(pd.NA, index=series.index, dtype="object")
        valid_int = num.notna() & np.isfinite(num) & (num % 1 == 0)
        if valid_int.any():
            as_str.loc[valid_int] = num.loc[valid_int].astype(np.int64).astype(str)
        parsed = pd.to_datetime(as_str, format="%Y%m%d", errors="coerce")
    else:
        # Handle mixed object series containing 8-digit YYYYMMDD strings/ints or ISO strings.
        s_str = series.astype(str).str.strip()
        is_8digit = s_str.str.fullmatch(r"\d{8}", na=False)
        if is_8digit.all():
            parsed = pd.to_datetime(s_str, format="%Y%m%d", errors="coerce")
        else:
            parsed = pd.to_datetime(series, errors="coerce")
            if is_8digit.any():
                parsed_8 = pd.to_datetime(s_str.where(is_8digit), format="%Y%m%d", errors="coerce")
                parsed = parsed.where(~is_8digit, parsed_8)
    if getattr(parsed.dt, "tz", None) is not None:
        parsed = parsed.dt.tz_convert(SHANGHAI_TZ).dt.tz_localize(None)
    return parsed.dt.normalize().astype("datetime64[ns]")


__all__ = [
    "SHANGHAI_TZ",
    "normalize_trade_date_series",
    "parse_trade_date",
    "shanghai_now",
    "shanghai_today",
    "shanghai_today_iso",
    "utc_now",
    "utc_now_iso",
]
