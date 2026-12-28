"""Build a point-in-time shareholder-count (GDHS) daily panel.

The Tushare ``stk_holdernumber`` endpoint exposes the report period
(``end_date``), the public announcement date (``ann_date``), and the actual
shareholder count (``holder_num``).  A signal may use a disclosure only on or
after ``ann_date``.  Using ``end_date`` as the effective date leaks future
information, often by several weeks.

This script keeps a resumable raw API cache and creates an admission-grade
daily panel whose values become effective on the first trading session on or
after the announcement date.  Writes are atomic: the production parquet is
replaced only after the rebuilt file passes its invariants.

Usage
-----
    # Download/refresh the raw cache, then rebuild the daily PIT panel.
    short-alpha-admission data-refresh --set refresh.action=rebuild_gdhs

    # Rebuild from an existing raw cache without calling Tushare.
    short-alpha-admission data-refresh --set refresh.action=verify
"""

from __future__ import annotations

import shutil
import time
import json
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.data import normalize_stock_code
from short_alpha_admission.infrastructure.files import atomic_write_parquet


RATE_LIMIT_SLEEP = 0.13
DEFAULT_MIN_FREE_GIB = 2.0
RAW_COLUMNS = ["stock_code", "ann_date", "end_date", "holder_num"]
TOP10_RAW_COLUMNS = [
    "stock_code", "ann_date", "end_date", "holder_name", "hold_amount", "hold_ratio",
]
DAILY_COLUMNS = [
    "stock_code",
    "trade_date",
    "source_ann_date",
    "source_end_date",
    "gdhs_count_current",
    "holder_number_1q",
    "gdhs_change_pct",
    "gdhs_age_days",
    "top10_source_ann_date",
    "top10_source_end_date",
    "top10_total_ratio",
    "top10_herfindahl",
    "top10_top1_ratio",
]


def ensure_free_space(path: Path, min_free_gib: float) -> None:
    """Fail before a chunked rebuild if its target volume is nearly full."""
    if min_free_gib < 0:
        raise ValueError("min_free_gib must be non-negative")
    path.mkdir(parents=True, exist_ok=True)
    free_bytes = shutil.disk_usage(path).free
    required_bytes = int(min_free_gib * 1024 ** 3)
    if free_bytes < required_bytes:
        free_gib = free_bytes / 1024 ** 3
        raise RuntimeError(
            f"insufficient free disk for GDHS rebuild: {free_gib:.2f} GiB available; "
            f"require at least {min_free_gib:.2f} GiB on {path}"
        )


def rebuilt_panel_is_current(path: Path, through_date: str) -> bool:
    """Return whether an atomic prior rebuild already covers the requested date."""
    if not path.is_file():
        return False
    required = {"trade_date", "source_ann_date", "gdhs_count_current"}
    try:
        import pyarrow.parquet as pq

        if not required.issubset(set(pq.ParquetFile(path).schema.names)):
            return False
        dates = pd.read_parquet(path, columns=["trade_date"])
    except (OSError, ValueError):
        return False
    observed = pd.to_datetime(dates["trade_date"], errors="coerce").max()
    return bool(not pd.isna(observed) and observed.normalize() >= pd.Timestamp(through_date).normalize())


def raw_refresh_is_current(data_root: Path, through_date: str) -> bool:
    """Return whether every raw GDHS endpoint was observed on/after T."""
    path = data_root / "tushare" / "gdhs_refresh_receipt.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        observed = pd.Timestamp(payload["observed_at"])
    except (OSError, KeyError, ValueError, json.JSONDecodeError):
        return False
    if observed.tzinfo is not None:
        observed = observed.tz_convert("Asia/Shanghai").tz_localize(None)
    return bool(
        payload.get("status") == "PASS"
        and payload.get("holdernumber_complete") is True
        and payload.get("top10_complete") is True
        and observed.normalize() >= pd.Timestamp(through_date).normalize()
    )


def _write_refresh_receipt(
    data_root: Path, raw: pd.DataFrame, top10_raw: pd.DataFrame | None,
    *, holdernumber_complete: bool, top10_complete: bool,
) -> None:
    path = data_root / "tushare" / "gdhs_refresh_receipt.json"
    payload = {
        "schema_version": "gdhs_raw_refresh/1.0",
        "status": "PASS",
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "holdernumber_complete": bool(holdernumber_complete),
        "top10_complete": bool(top10_complete),
        "holdernumber_stock_count": int(raw["stock_code"].nunique()),
        "holdernumber_max_ann_date": str(pd.to_datetime(raw["ann_date"]).max().date()),
        "top10_stock_count": int(top10_raw["stock_code"].nunique()) if top10_raw is not None else 0,
        "top10_max_ann_date": (
            str(pd.to_datetime(top10_raw["ann_date"]).max().date())
            if top10_raw is not None and not top10_raw.empty else None
        ),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _load_stock_basic(data_root: Path, through_date: str | None = None) -> pd.DataFrame:
    path = data_root / "tushare" / "stock_basic" / "static.parquet"
    if not path.exists():
        raise FileNotFoundError(f"stock_basic not found: {path}")
    available = set(pd.read_parquet(path).columns)
    columns = [column for column in ["stock_code", "list_date", "delist_date"] if column in available]
    frame = pd.read_parquet(path, columns=columns)
    frame["stock_code"] = frame["stock_code"].map(normalize_stock_code)
    if through_date and {"list_date", "delist_date"}.issubset(frame.columns):
        target = pd.Timestamp(through_date).normalize()
        listed = pd.to_datetime(frame["list_date"], format="%Y%m%d", errors="coerce")
        delisted = pd.to_datetime(frame["delist_date"], format="%Y%m%d", errors="coerce")
        frame = frame.loc[listed.le(target) & (delisted.isna() | delisted.ge(target))]
    return frame.dropna(subset=["stock_code"]).drop_duplicates("stock_code")


def _load_trade_dates(data_root: Path) -> pd.DataFrame:
    path = data_root / "tushare" / "trade_cal" / "all.parquet"
    if not path.exists():
        raise FileNotFoundError(f"trade calendar not found: {path}")
    frame = pd.read_parquet(path)
    frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
    if "is_open" in frame.columns:
        frame = frame[pd.to_numeric(frame["is_open"], errors="coerce").eq(1)]
    return (
        frame[["trade_date"]]
        .dropna()
        .drop_duplicates()
        .sort_values("trade_date")
        .reset_index(drop=True)
    )


def _to_ts_code(stock_code: str) -> str:
    exchange, code = stock_code.split(".", 1)
    suffix = "SH" if exchange == "sh" else "BJ" if exchange == "bj" else "SZ"
    return f"{code}.{suffix}"


def _normalise_raw(raw: pd.DataFrame) -> pd.DataFrame:
    missing = sorted(set(RAW_COLUMNS) - set(raw.columns))
    if missing:
        raise ValueError(f"GDHS raw cache missing columns: {missing}")
    frame = raw[RAW_COLUMNS].copy()
    frame["stock_code"] = frame["stock_code"].map(normalize_stock_code)
    frame["ann_date"] = pd.to_datetime(frame["ann_date"], errors="coerce")
    frame["end_date"] = pd.to_datetime(frame["end_date"], errors="coerce")
    frame["holder_num"] = pd.to_numeric(frame["holder_num"], errors="coerce")
    frame = frame.dropna(subset=RAW_COLUMNS)
    frame = frame[frame["holder_num"].gt(0)]
    frame = frame[frame["ann_date"].ge(frame["end_date"])]
    return (
        frame.drop_duplicates()
        .sort_values(["stock_code", "ann_date", "end_date", "holder_num"])
        .reset_index(drop=True)
    )


def _normalise_top10_raw(raw: pd.DataFrame) -> pd.DataFrame:
    missing = sorted(set(TOP10_RAW_COLUMNS) - set(raw.columns))
    if missing:
        raise ValueError(f"GDHS top-10 raw cache missing columns: {missing}")
    frame = raw[TOP10_RAW_COLUMNS].copy()
    frame["stock_code"] = frame["stock_code"].map(normalize_stock_code)
    frame["ann_date"] = pd.to_datetime(frame["ann_date"], errors="coerce")
    frame["end_date"] = pd.to_datetime(frame["end_date"], errors="coerce")
    frame["holder_name"] = frame["holder_name"].astype("string")
    frame["hold_amount"] = pd.to_numeric(frame["hold_amount"], errors="coerce")
    frame["hold_ratio"] = pd.to_numeric(frame["hold_ratio"], errors="coerce")
    frame = frame.dropna(subset=["stock_code", "ann_date", "end_date", "holder_name", "hold_ratio"])
    frame = frame[frame["hold_ratio"].ge(0) & frame["ann_date"].ge(frame["end_date"])]
    return (
        frame.drop_duplicates()
        .sort_values(["stock_code", "ann_date", "end_date", "hold_ratio"], ascending=[True, True, True, False])
        .reset_index(drop=True)
    )


def _download_raw(
    pro,
    codes: list[str],
    cache_path: Path,
    *,
    refresh: bool,
    sleep_seconds: float = RATE_LIMIT_SLEEP,
    checkpoint_every: int = 100,
) -> pd.DataFrame:
    cached = pd.DataFrame(columns=RAW_COLUMNS)
    if cache_path.exists():
        cached = _normalise_raw(pd.read_parquet(cache_path))
    cached_codes = set(cached["stock_code"])
    pending = codes if refresh else [code for code in codes if code not in cached_codes]
    print(
        f"Raw cache: {len(cached):,} rows / {len(cached_codes):,} stocks; "
        f"API requests pending: {len(pending):,}",
        flush=True,
    )

    downloaded: list[pd.DataFrame] = []
    failures: list[str] = []
    for index, stock_code in enumerate(pending, 1):
        if index > 1:
            time.sleep(sleep_seconds)
        result = None
        for attempt in range(3):
            try:
                result = pro.stk_holdernumber(
                    ts_code=_to_ts_code(stock_code),
                    fields="ts_code,ann_date,end_date,holder_num",
                )
                break
            except Exception as exc:
                if attempt == 2:
                    failures.append(stock_code)
                    print(
                        f"[{index}/{len(pending)}] {stock_code}: {type(exc).__name__}: {exc}",
                        flush=True,
                    )
                else:
                    time.sleep(3.0 if "频率超限" in str(exc) else float(attempt + 1))
        if result is None or result.empty:
            continue
        result = result.copy()
        result["stock_code"] = stock_code
        downloaded.append(result[["stock_code", "ann_date", "end_date", "holder_num"]])

        if index % checkpoint_every == 0:
            combined = _normalise_raw(pd.concat([cached, *downloaded], ignore_index=True))
            atomic_write_parquet(combined, cache_path)
            cached = combined
            downloaded.clear()
            print(
                f"Checkpoint {index}/{len(pending)}: {len(cached):,} rows, "
                f"{cached.stock_code.nunique():,} stocks, failures={len(failures)}",
                flush=True,
            )

    combined = _normalise_raw(pd.concat([cached, *downloaded], ignore_index=True))
    # Keep historical cache rows. Exact duplicate removal above makes refreshes idempotent.
    atomic_write_parquet(combined, cache_path)
    if refresh and failures:
        raise RuntimeError(
            f"GDHS raw refresh did not observe {len(failures)} stocks: "
            + ",".join(failures[:10])
        )
    covered = combined.loc[combined["stock_code"].isin(codes), "stock_code"].nunique()
    coverage = covered / max(len(codes), 1)
    if coverage < 0.95:
        raise RuntimeError(
            f"GDHS raw coverage is only {coverage:.1%}: "
            f"{covered}/{len(codes)} stocks"
        )
    print(
        f"Download complete: {len(combined):,} rows, "
        f"{combined.stock_code.nunique():,} stocks, failures={len(failures)}",
        flush=True,
    )
    return combined


def _download_top10_raw(
    pro,
    codes: list[str],
    cache_path: Path,
    *,
    refresh: bool,
    sleep_seconds: float = RATE_LIMIT_SLEEP,
    checkpoint_every: int = 100,
) -> pd.DataFrame:
    cached = pd.DataFrame(columns=TOP10_RAW_COLUMNS)
    if cache_path.exists():
        cached = _normalise_top10_raw(pd.read_parquet(cache_path))
    cached_codes = set(cached["stock_code"])
    pending = codes if refresh else [code for code in codes if code not in cached_codes]
    print(
        f"Top-10 raw cache: {len(cached):,} rows / {len(cached_codes):,} stocks; "
        f"API requests pending: {len(pending):,}",
        flush=True,
    )

    downloaded: list[pd.DataFrame] = []
    failures: list[str] = []
    for index, stock_code in enumerate(pending, 1):
        if index > 1:
            time.sleep(sleep_seconds)
        result = None
        for attempt in range(3):
            try:
                result = pro.top10_holders(
                    ts_code=_to_ts_code(stock_code),
                    fields="ts_code,ann_date,end_date,holder_name,hold_amount,hold_ratio",
                )
                break
            except Exception as exc:
                if attempt == 2:
                    failures.append(stock_code)
                    print(
                        f"[top10 {index}/{len(pending)}] {stock_code}: "
                        f"{type(exc).__name__}: {exc}", flush=True,
                    )
                else:
                    time.sleep(3.0 if "频率超限" in str(exc) else float(attempt + 1))
        if result is None or result.empty:
            continue
        result = result.copy()
        result["stock_code"] = stock_code
        downloaded.append(result[TOP10_RAW_COLUMNS])

        if index % checkpoint_every == 0:
            combined = _normalise_top10_raw(pd.concat([cached, *downloaded], ignore_index=True))
            atomic_write_parquet(combined, cache_path)
            cached = combined
            downloaded.clear()
            print(
                f"Top-10 checkpoint {index}/{len(pending)}: {len(cached):,} rows, "
                f"{cached.stock_code.nunique():,} stocks, failures={len(failures)}",
                flush=True,
            )

    combined = _normalise_top10_raw(pd.concat([cached, *downloaded], ignore_index=True))
    atomic_write_parquet(combined, cache_path)
    if refresh and failures:
        raise RuntimeError(
            f"top-10 raw refresh did not observe {len(failures)} stocks: "
            + ",".join(failures[:10])
        )
    covered = combined.loc[combined["stock_code"].isin(codes), "stock_code"].nunique()
    coverage = covered / max(len(codes), 1)
    if coverage < 0.90:
        raise RuntimeError(
            f"top-10 raw coverage is only {coverage:.1%}: "
            f"{covered}/{len(codes)} stocks"
        )
    print(
        f"Top-10 download complete: {len(combined):,} rows, "
        f"{combined.stock_code.nunique():,} stocks, failures={len(failures)}",
        flush=True,
    )
    return combined


def _build_pit_events(raw: pd.DataFrame) -> pd.DataFrame:
    """Convert raw announcements into one as-of snapshot event per stock/date."""
    raw = _normalise_raw(raw)
    rows: list[dict[str, object]] = []
    for stock_code, stock_rows in raw.groupby("stock_code", sort=False):
        known_periods: dict[pd.Timestamp, float] = {}
        for ann_date, announcements in stock_rows.groupby("ann_date", sort=True):
            for record in announcements.sort_values("end_date").itertuples(index=False):
                known_periods[pd.Timestamp(record.end_date)] = float(record.holder_num)
            current_period = max(known_periods)
            prior_periods = [period for period in known_periods if period < current_period]
            prior_value = known_periods[max(prior_periods)] if prior_periods else np.nan
            current_value = known_periods[current_period]
            change_pct = (
                (current_value / prior_value - 1.0) * 100.0
                if pd.notna(prior_value) and prior_value > 0
                else np.nan
            )
            rows.append({
                "stock_code": stock_code,
                "source_ann_date": pd.Timestamp(ann_date),
                "source_end_date": current_period,
                "gdhs_count_current": current_value,
                "holder_number_1q": prior_value,
                "gdhs_change_pct": change_pct,
            })
    return pd.DataFrame(rows).sort_values(["stock_code", "source_ann_date"]).reset_index(drop=True)


def _build_top10_events(raw: pd.DataFrame) -> pd.DataFrame:
    raw = _normalise_top10_raw(raw)
    # Corrections can repeat a holder in one announcement/report snapshot.
    # Keep the largest reported position, then take the ten largest holders.
    snapshots = (
        raw.sort_values("hold_amount", ascending=False, na_position="last")
        .drop_duplicates(["stock_code", "ann_date", "end_date", "holder_name"])
        .groupby(["stock_code", "ann_date", "end_date"], sort=True, group_keys=False)
        .head(10)
    )
    rows: list[dict[str, object]] = []
    for (stock_code, ann_date, end_date), group in snapshots.groupby(
        ["stock_code", "ann_date", "end_date"], sort=True
    ):
        ratios = group["hold_ratio"].dropna().clip(lower=0)
        total = float(ratios.sum())
        weights = ratios / total if total > 0 else ratios * np.nan
        rows.append({
            "stock_code": stock_code,
            "top10_source_ann_date": pd.Timestamp(ann_date),
            "top10_source_end_date": pd.Timestamp(end_date),
            "top10_total_ratio": total,
            "top10_herfindahl": float((weights ** 2).sum()) if total > 0 else np.nan,
            "top10_top1_ratio": float(ratios.max()) if not ratios.empty else np.nan,
        })
    events = pd.DataFrame(rows)
    if events.empty:
        return events
    # At an announcement date, use the newest report period then known.
    return (
        events.sort_values(["stock_code", "top10_source_ann_date", "top10_source_end_date"])
        .drop_duplicates(["stock_code", "top10_source_ann_date"], keep="last")
        .reset_index(drop=True)
    )


def _forward_fill_daily(
    events: pd.DataFrame,
    trade_dates: pd.DataFrame,
    top10_events: pd.DataFrame | None = None,
    *,
    chunk_dir: Path | None = None,
) -> pd.DataFrame:
    """Expose each event only on/after its public announcement date.

    Uses chunked parquet writes to keep peak memory low.
    When chunk_dir is given, writes per-batch parquet files and merges at the end.
    """
    dates = trade_dates[["trade_date"]].copy()
    # pandas 3 preserves Arrow parquet timestamp units. merge_asof requires
    # byte-identical dtypes, so normalise every time key instead of depending
    # on whether the latest calendar merge happened to write ns or us.
    dates["trade_date"] = pd.to_datetime(dates["trade_date"], errors="coerce").astype("datetime64[ns]")
    dates = dates.dropna().drop_duplicates().sort_values("trade_date")
    events = events.copy()
    events["source_ann_date"] = pd.to_datetime(
        events["source_ann_date"], errors="coerce"
    ).astype("datetime64[ns]")
    if top10_events is not None and not top10_events.empty:
        top10_events = top10_events.copy()
        top10_events["top10_source_ann_date"] = pd.to_datetime(
            top10_events["top10_source_ann_date"], errors="coerce"
        ).astype("datetime64[ns]")

    CHUNK_SIZE = 200
    piece_buffer: list[pd.DataFrame] = []
    chunk_index = 0

    top10_by_stock = {}
    if top10_events is not None and not top10_events.empty:
        top10_by_stock = {
            code: group.sort_values("top10_source_ann_date")
            for code, group in top10_events.groupby("stock_code", sort=False)
        }

    n_stocks = events.stock_code.nunique()

    for index, (stock_code, stock_events) in enumerate(
        events.groupby("stock_code", sort=False), 1
    ):
        first_ann = stock_events["source_ann_date"].min()
        stock_dates = dates[dates["trade_date"].ge(first_ann)]
        if stock_dates.empty:
            continue
        piece = pd.merge_asof(
            stock_dates,
            stock_events.sort_values("source_ann_date"),
            left_on="trade_date",
            right_on="source_ann_date",
            direction="backward",
            allow_exact_matches=True,
        )
        piece["stock_code"] = stock_code
        if stock_code in top10_by_stock:
            piece = pd.merge_asof(
                piece.sort_values("trade_date"),
                top10_by_stock[stock_code].drop(columns=["stock_code"]),
                left_on="trade_date",
                right_on="top10_source_ann_date",
                direction="backward",
                allow_exact_matches=True,
            )
        piece_buffer.append(piece)

        if chunk_dir is not None and (len(piece_buffer) >= CHUNK_SIZE or index == n_stocks):
            _flush_chunk(piece_buffer, chunk_dir, chunk_index)
            chunk_index += 1
            piece_buffer = []

        if index % 1000 == 0:
            print(f"PIT expansion: {index}/{n_stocks} stocks", flush=True)

    if chunk_dir is not None and chunk_dir.exists():
        # Merge all chunk parquets into a single result
        import pyarrow.parquet as pq

        chunk_files = sorted(chunk_dir.glob("chunk_*.parquet"))
        if not chunk_files:
            return pd.DataFrame(columns=DAILY_COLUMNS)
        daily = pd.concat(
            [pq.read_table(f).to_pandas() for f in chunk_files],
            ignore_index=True,
        )
        shutil.rmtree(chunk_dir, ignore_errors=True)
    else:
        if not piece_buffer:
            return pd.DataFrame(columns=DAILY_COLUMNS)
        daily = pd.concat(piece_buffer, ignore_index=True)
        piece_buffer.clear()

    daily = daily.dropna(subset=["gdhs_count_current"])
    daily["gdhs_age_days"] = (
        daily["trade_date"] - daily["source_ann_date"]
    ).dt.days.astype("int32")
    for column in (
        "top10_source_ann_date", "top10_source_end_date", "top10_total_ratio",
        "top10_herfindahl", "top10_top1_ratio",
    ):
        if column not in daily.columns:
            daily[column] = pd.NaT if column.endswith("_date") else np.nan
    return daily[DAILY_COLUMNS].sort_values(["stock_code", "trade_date"]).reset_index(drop=True)


def _flush_chunk(
    buffer: list[pd.DataFrame],
    chunk_dir: Path | None,
    chunk_index: int,
) -> None:
    """Write one chunk of stock pieces to a parquet file."""
    if not buffer:
        return
    chunk = pd.concat(buffer, ignore_index=True)
    buffer.clear()
    if chunk_dir is None:
        return
    chunk_dir.mkdir(parents=True, exist_ok=True)
    from short_alpha_admission.infrastructure.files import atomic_write_parquet
    out = chunk_dir / f"chunk_{chunk_index:04d}.parquet"
    atomic_write_parquet(chunk, out)



def _validate_daily(daily: pd.DataFrame, raw: pd.DataFrame) -> None:
    if daily.empty:
        raise ValueError("rebuilt GDHS daily panel is empty")
    if daily.duplicated(["stock_code", "trade_date"]).any():
        raise ValueError("rebuilt GDHS panel has duplicate stock/date rows")
    if daily["source_ann_date"].gt(daily["trade_date"]).any():
        raise ValueError("PIT violation: source_ann_date is after trade_date")
    if daily["source_end_date"].gt(daily["source_ann_date"]).any():
        raise ValueError("invalid disclosure: source_end_date is after source_ann_date")
    known_top10 = daily["top10_source_ann_date"].notna()
    if daily.loc[known_top10, "top10_source_ann_date"].gt(daily.loc[known_top10, "trade_date"]).any():
        raise ValueError("PIT violation: top10_source_ann_date is after trade_date")
    if daily.loc[known_top10, "top10_source_end_date"].gt(daily.loc[known_top10, "top10_source_ann_date"]).any():
        raise ValueError("invalid top-10 disclosure: end date is after announcement date")
    if daily["gdhs_count_current"].le(0).any():
        raise ValueError("GDHS count must be positive")
    expected = raw["stock_code"].nunique()
    actual = daily["stock_code"].nunique()
    if actual / max(expected, 1) < 0.95:
        raise ValueError(f"daily PIT stock coverage too low: {actual}/{expected}")


def rebuild(
    raw: pd.DataFrame,
    trade_dates: pd.DataFrame,
    top10_raw: pd.DataFrame | None = None,
    *,
    chunk_dir: Path | None = None,
) -> pd.DataFrame:
    events = _build_pit_events(raw)
    top10_events = _build_top10_events(top10_raw) if top10_raw is not None and not top10_raw.empty else None
    daily = _forward_fill_daily(events, trade_dates, top10_events, chunk_dir=chunk_dir)
    _validate_daily(daily, _normalise_raw(raw))
    return daily


@dataclass(frozen=True)
class GDHSRefreshResult:
    status: str
    output_path: Path
    daily: pd.DataFrame | None


def refresh_gdhs(
    data_root: Path,
    *,
    token: str | None = None,
    refresh: bool = False,
    skip_download: bool = False,
    without_top10: bool = False,
    max_stocks: int | None = None,
    sleep_seconds: float = RATE_LIMIT_SLEEP,
    through_date: str | None = None,
    skip_if_current: bool = False,
    min_free_gib: float = DEFAULT_MIN_FREE_GIB,
) -> GDHSRefreshResult:
    """Refresh the raw disclosure cache and atomically rebuild its PIT panel."""
    data_root = data_root.resolve()
    raw_path = data_root / "tushare" / "gdhs_raw_pit.parquet"
    top10_raw_path = data_root / "tushare" / "gdhs_top10_raw_pit.parquet"
    output_path = data_root / "tushare" / "gdhs_daily_rebuilt.parquet"
    if skip_if_current:
        if not through_date:
            raise ValueError("--skip-if-current requires --through-date")
        panel_current = rebuilt_panel_is_current(output_path, through_date)
        raw_current = skip_download or raw_refresh_is_current(data_root, through_date)
        if panel_current and raw_current:
            return GDHSRefreshResult("CURRENT", output_path, None)
    codes = sorted(_load_stock_basic(data_root, through_date)["stock_code"].unique())
    if max_stocks:
        codes = codes[:max_stocks]

    raw_stage_dir: Path | None = None
    staged_raw_path: Path | None = None
    staged_top10_path: Path | None = None
    if skip_download:
        if not raw_path.exists():
            raise FileNotFoundError(f"raw PIT cache does not exist: {raw_path}")
        raw = _normalise_raw(pd.read_parquet(raw_path))
        raw = raw[raw["stock_code"].isin(codes)]
        top10_raw = (
            _normalise_top10_raw(pd.read_parquet(top10_raw_path))
            if top10_raw_path.exists() and not without_top10
            else None
        )
    else:
        from qdata.providers.daily_refresh import tushare_client
        raw_stage_dir = Path(tempfile.mkdtemp(prefix=".gdhs_raw_refresh_", dir=raw_path.parent))
        staged_raw_path = raw_stage_dir / raw_path.name
        staged_top10_path = raw_stage_dir / top10_raw_path.name
        from short_alpha_admission.infrastructure.files import atomic_copy_file
        if raw_path.is_file():
            atomic_copy_file(raw_path, staged_raw_path)
        if top10_raw_path.is_file():
            atomic_copy_file(top10_raw_path, staged_top10_path)
        try:
            raw = _download_raw(
                tushare_client(token, timeout=60),
                codes,
                staged_raw_path,
                refresh=refresh,
                sleep_seconds=sleep_seconds,
            )
            top10_raw = None if without_top10 else _download_top10_raw(
                tushare_client(token, timeout=60),
                codes,
                staged_top10_path,
                refresh=refresh,
                sleep_seconds=sleep_seconds,
            )
        except BaseException:
            shutil.rmtree(raw_stage_dir, ignore_errors=True)
            raise

    trade_dates = _load_trade_dates(data_root)
    if through_date:
        through = pd.Timestamp(through_date).normalize()
        trade_dates = trade_dates.loc[trade_dates["trade_date"].le(through)].copy()
        if trade_dates.empty or trade_dates["trade_date"].max() < through:
            raise RuntimeError(f"trade calendar does not contain requested date: {through.date()}")

    ensure_free_space(output_path.parent, min_free_gib)
    chunk_dir = Path(tempfile.mkdtemp(prefix=".gdhs_pit_chunks_", dir=output_path.parent))
    print("Building announcement-date PIT daily panel (chunked)...", flush=True)
    try:
        daily = rebuild(raw, trade_dates, top10_raw, chunk_dir=chunk_dir)
    except BaseException:
        shutil.rmtree(chunk_dir, ignore_errors=True)
        if raw_stage_dir is not None:
            shutil.rmtree(raw_stage_dir, ignore_errors=True)
        raise
    try:
        atomic_write_parquet(daily, output_path)
        if not skip_download:
            if staged_raw_path is None or raw_stage_dir is None:
                raise RuntimeError("GDHS raw refresh staging was not initialized")
            os.replace(staged_raw_path, raw_path)
            if top10_raw is not None:
                if staged_top10_path is None:
                    raise RuntimeError("GDHS top-10 staging was not initialized")
                os.replace(staged_top10_path, top10_raw_path)
            _write_refresh_receipt(
                data_root, raw, top10_raw,
                holdernumber_complete=max_stocks is None,
                top10_complete=top10_raw is not None and max_stocks is None,
            )
    finally:
        if raw_stage_dir is not None:
            shutil.rmtree(raw_stage_dir, ignore_errors=True)
    return GDHSRefreshResult("REBUILT", output_path, daily)
