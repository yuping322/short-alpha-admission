from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pandas as pd


DESTINATIONS = {
    "stock_daily": ("stocks", True),
    "stk_limit": ("tushare/stk_limit", True),
    "daily_basic": ("tushare/daily_basic", True),
    "moneyflow": ("tushare/moneyflow", True),
    "benchmark_csi1000": ("benchmark/benchmark_csi1000.parquet", False),
    "trade_calendar": ("tushare/trade_cal/all.parquet", False),
    "option_pcr": ("cross_asset/option_pcr.parquet", False),
    "e5c_factor_cache": ("factor_cache/e5c_embedded_v2", False),
    "industry_pit": ("industry_pit", True),
    "lhb_detail_summary": ("daily_refresh/lhb_detail_summary", False),
}

# Historical qsearch caches are one parquet file per stock.  Rewriting every
# file every evening is slow and makes interruption likely.  Daily releases
# therefore use small immutable overlays; LocalTushareProvider reads them after
# the legacy files so a same-key overlay is authoritative.
DAILY_OVERLAY_DATASETS = {
    "stock_daily", "stk_limit", "daily_basic", "moneyflow", "industry_pit", "lhb_detail_summary",
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _merge(existing: pd.DataFrame, incoming: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    existing = existing.copy()
    incoming = incoming.copy()
    # Older local aggregates may have stored dates as strings while Tushare
    # normalization yields timestamps.  Normalize merge keys before concat so
    # pyarrow never receives a mixed object column on an idempotent retry.
    date_columns = {
        column for column in set(existing.columns) | set(incoming.columns)
        if "date" in column.lower()
    }
    for key in date_columns:
        if key in existing.columns:
            existing[key] = pd.to_datetime(existing[key], errors="coerce")
        if key in incoming.columns:
            incoming[key] = pd.to_datetime(incoming[key], errors="coerce")
    combined = pd.concat([existing, incoming], ignore_index=True) if not existing.empty else incoming.copy()
    return combined.drop_duplicates(keys, keep="last").sort_values(keys).reset_index(drop=True)


def _atomic_parquet(frame: pd.DataFrame, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".refreshing")
    frame.to_parquet(temporary, index=False)
    os.replace(temporary, target)


def _write_publication(frame: pd.DataFrame, target: Path, data_root: Path, stage_root: Path | None) -> Path:
    destination = target if stage_root is None else stage_root / target.relative_to(data_root)
    _atomic_parquet(frame, destination)
    return destination


def publish_dataset(
    data_root: Path,
    dataset_id: str,
    incoming: pd.DataFrame,
    *,
    stage_root: Path | None = None,
    trade_date: str | None = None,
) -> list[dict[str, object]]:
    """Prepare an already validated batch for canonical publication.

    With ``stage_root`` all target files are materialized under a private
    publish stage.  ``commit_staged_publications`` makes them visible only
    after every dataset prepared successfully.
    """
    relative, per_stock = DESTINATIONS[dataset_id]
    if dataset_id in DAILY_OVERLAY_DATASETS:
        if incoming.empty and dataset_id != "lhb_detail_summary":
            return []
        if incoming.empty and trade_date is None:
            raise ValueError("trade_date is required for an empty LHB publication")
        date = pd.Timestamp(trade_date if incoming.empty else incoming["trade_date"].iloc[0]).strftime("%Y-%m-%d")
        target = data_root / "daily_refresh" / dataset_id / f"trade_date={date}.parquet"
        sort_keys = [column for column in ["stock_code", "trade_date", "event_id"] if column in incoming]
        artifact = incoming.sort_values(sort_keys) if sort_keys else incoming.copy()
        staged = _write_publication(artifact, target, data_root, stage_root)
        return [{"path": str(target), "rows": int(len(incoming)), "sha256": sha256(staged)}]
    if dataset_id == "e5c_factor_cache":
        if incoming.empty:
            return []
        date = pd.Timestamp(incoming["trade_date"].iloc[0]).strftime("%Y-%m-%d")
        target = data_root / relative / date[:4] / date / "factors.parquet"
        artifact = incoming.rename(columns={"trade_date": "date", "stock_code": "symbol"})
        staged = _write_publication(artifact, target, data_root, stage_root)
        return [{"path": str(target), "rows": int(len(artifact)), "sha256": sha256(staged)}]
    keys = ["stock_code", "trade_date"] if per_stock else (["trade_date", "option_symbol"] if dataset_id == "option_pcr" else ["trade_date"] if dataset_id != "trade_calendar" else ["exchange", "trade_date"])
    records: list[dict[str, object]] = []
    if per_stock:
        base = data_root / relative
        for code, group in incoming.groupby("stock_code", sort=True):
            target = base / f"{code.replace('.', '_')}.parquet"
            existing = pd.read_parquet(target) if target.exists() else pd.DataFrame(columns=group.columns)
            merged = _merge(existing, group, keys)
            staged = _write_publication(merged, target, data_root, stage_root)
            records.append({"path": str(target), "rows": int(len(group)), "sha256": sha256(staged)})
    else:
        target = data_root / relative
        existing = pd.read_parquet(target) if target.exists() else pd.DataFrame(columns=incoming.columns)
        merged = _merge(existing, incoming, keys)
        staged = _write_publication(merged, target, data_root, stage_root)
        records.append({"path": str(target), "rows": int(len(incoming)), "sha256": sha256(staged)})
    return records


def commit_staged_publications(data_root: Path, stage_root: Path) -> None:
    """Promote a fully prepared date batch into canonical cache paths."""
    for staged in sorted(stage_root.rglob("*.parquet")):
        target = data_root / staged.relative_to(stage_root)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staged, target)
