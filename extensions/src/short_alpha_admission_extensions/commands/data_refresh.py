#!/usr/bin/env python3
"""Refresh canonical daily data required by the forward paper book."""
from __future__ import annotations
from typing import Any

import logging

from datetime import datetime, timezone
import hashlib
import json
import os
import shutil
import tempfile
import time
from pathlib import Path

import pandas as pd
from short_alpha_admission.infrastructure.files import atomic_write_json, atomic_write_parquet, atomic_write_text

from short_alpha_admission.data import normalize_stock_code
from short_alpha_admission.config import RefreshConfig, RunConfig, load_config
from short_alpha_admission.config.card_loader import load_card
from short_alpha_admission.data.release import publish_existing_release, verify_release
from short_alpha_admission.infrastructure.paths import canonical_output_root
from short_alpha_admission.contracts.data_source import check_source_auth_error
from short_alpha_admission.refresh import DailyRefresh
from short_alpha_admission.refresh.orchestrator import CORE_DATASETS, EXTENDED_DATASETS
from short_alpha_admission.refresh.sources import RoutedSource
from short_alpha_admission.refresh.receipts import receipt_file_lock, receipt_for
from short_alpha_admission.market_data.contracts import canonical_dataset_id
from short_alpha_admission.plugins.registry import build_registry
from short_alpha_admission_extensions.data_sources.refresh_sources import (
    AkshareLHBSource,
    TushareDailySource,
)


def _token(project_root: Path) -> str:
    for env_key in ("TUSHARE_TOKEN", "ANALYSIS_TUSHARE_TOKEN"):
        token = os.environ.get(env_key, "").strip()
        if token:
            return token
    env = project_root / ".env"
    if env.exists():
        parsed: dict[str, str] = {}
        for line in env.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            key, sep, value = stripped.partition("=")
            if sep:
                parsed[key.strip()] = value.strip().strip("'\"")
        for env_key in ("TUSHARE_TOKEN", "ANALYSIS_TUSHARE_TOKEN"):
            if parsed.get(env_key):
                return parsed[env_key]
    return ""


FINA_FIELDS = (
    "ts_code,ann_date,end_date,roe,roe_waa,netprofit_margin,grossprofit_margin,"
    "eps,basic_eps,dt_eps,netprofit_yoy,equity_yoy,assets_yoy,dt_netprofit_yoy,"
    "current_ratio,debt_to_assets,assets_to_eqt,assets_turn,inv_turn,roa,bps,"
    "ocf_to_profit,ocfps"
)


def _raw_receipt_is_current(path: Path, through_date: str) -> bool:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        observed = pd.Timestamp(payload["observed_at"])
    except (OSError, KeyError, ValueError, json.JSONDecodeError):
        return False
    if observed.tzinfo is not None:
        observed = observed.tz_convert("Asia/Shanghai").tz_localize(None)
    return bool(
        payload.get("status") == "PASS"
        and payload.get("complete") is True
        and observed.normalize() >= pd.Timestamp(through_date).normalize()
    )


def _normalise_fina(frame: pd.DataFrame, stock_code: str) -> pd.DataFrame:
    renamed = frame.rename(
        columns={"ts_code": "stock_code", "ann_date": "pub_date", "end_date": "stat_date"},
    ).copy()
    renamed["stock_code"] = stock_code
    renamed["pub_date"] = pd.to_datetime(renamed.get("pub_date"), errors="coerce")
    renamed["stat_date"] = pd.to_datetime(renamed.get("stat_date"), errors="coerce")
    renamed = renamed.dropna(subset=["pub_date", "stat_date"])
    renamed = renamed.loc[renamed["pub_date"].ge(renamed["stat_date"])]
    return (
        renamed.drop_duplicates(["stock_code", "pub_date", "stat_date"], keep="last")
        .sort_values(["pub_date", "stat_date"])
        .reset_index(drop=True)
    )


def _fina_refresh_stage(
    data_root: Path,
    target: pd.Timestamp,
    codes: list[str],
) -> Path:
    request_identity = hashlib.sha256(
        json.dumps({
            "through_date": str(target.date()),
            "codes": codes,
            "fields": FINA_FIELDS,
        }, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()[:20]
    return (
        data_root / "tushare" / ".fina_indicator_refresh"
        / f"through_date={target.date()}" / f"request={request_identity}"
    )


def _write_empty_marker(path: Path) -> None:
    atomic_write_text(path, "", encoding="utf-8")


def _quarter_periods(start_ts: pd.Timestamp, end_ts: pd.Timestamp) -> list[str]:
    """Return YYYYMMDD quarter-end reporting periods covering [start_ts, end_ts]."""
    periods: list[str] = []
    for year in range(start_ts.year, end_ts.year + 1):
        for suffix in ("0331", "0630", "0930", "1231"):
            dt = pd.Timestamp(f"{year}{suffix}")
            if start_ts <= dt <= end_ts:
                periods.append(f"{year}{suffix}")
    return periods


def _bulk_prefill_fina_indicator(
    pro: Any,
    output_dir: Path,
    data_stage: Path,
    empty_stage: Path,
    codes: list[str],
    target: pd.Timestamp,
) -> bool:
    """Populate staged fina_indicator files via period-chunked fina_indicator_vip (~8 calls vs 5,900)."""
    vip_fn = getattr(pro, "fina_indicator_vip", None)
    if not callable(vip_fn):
        return False
    periods = _quarter_periods(target - pd.Timedelta(days=750), target)
    if not periods:
        return False
    frames: list[pd.DataFrame] = []
    for period in periods:
        incoming = None
        for attempt in range(3):
            try:
                incoming = vip_fn(period=period, fields=FINA_FIELDS)
                break
            except Exception as exc:
                if attempt == 2:
                    logging.getLogger(__name__).warning("bulk fina_indicator VIP prefill failed (%s): %s", type(exc).__name__, exc)
                    return False
                time.sleep(float(attempt + 1))
        if isinstance(incoming, pd.DataFrame) and not incoming.empty:
            frames.append(incoming)
    if not frames:
        return False
    combined = pd.concat(frames, ignore_index=True)
    if "ts_code" not in combined.columns:
        return False
    combined["stock_code"] = combined["ts_code"].map(normalize_stock_code)
    code_set = set(codes)
    combined = combined.loc[combined["stock_code"].isin(code_set)].copy()
    grouped = {
        str(code): grp for code, grp in combined.groupby("stock_code", sort=False)
    }
    for code in codes:
        stem = code.replace(".", "_")
        staged_path = data_stage / f"{stem}.parquet"
        empty_path = empty_stage / f"{stem}.empty"
        if staged_path.is_file() or empty_path.is_file():
            continue
        raw = grouped.get(code)
        if raw is None or raw.empty:
            _write_empty_marker(empty_path)
            continue
        normalised = _normalise_fina(raw.drop(columns=["stock_code"], errors="ignore"), code)
        if normalised.empty:
            _write_empty_marker(empty_path)
            continue
        output_path = output_dir / f"{stem}.parquet"
        if output_path.is_file():
            existing = pd.read_parquet(output_path)
            normalised = _normalise_fina(
                pd.concat([existing, normalised], ignore_index=True), code,
            )
        atomic_write_parquet(normalised, staged_path)
    return True


def _refresh_fina_indicator_locked(
    pro: Any,
    data_root: Path,
    through_date: str,
    *,
    sleep_seconds: float = 0.13,
    max_stocks: int | None = None,
    skip_if_current: bool = False,
) -> dict[str, object]:
    """Refresh the slow financial-indicator cache and attest the observation time.

    Production files are not promoted until every requested API call succeeds.
    Empty responses are valid for stocks without reports; transport/API failures
    fail the entire refresh and leave the prior cache and receipt authoritative.
    """
    master_path = data_root / "tushare" / "stock_basic" / "static.parquet"
    if not master_path.is_file():
        raise FileNotFoundError(f"stock_basic not found: {master_path}")
    master = pd.read_parquet(master_path)
    master["stock_code"] = master["stock_code"].map(normalize_stock_code)
    target = pd.Timestamp(through_date).normalize()
    listed = pd.to_datetime(master.get("list_date"), format="%Y%m%d", errors="coerce")
    delisted = pd.to_datetime(master.get("delist_date"), format="%Y%m%d", errors="coerce")
    codes = sorted(master.loc[
        listed.le(target) & (delisted.isna() | delisted.ge(target)), "stock_code",
    ].dropna().unique())
    if max_stocks is not None:
        codes = codes[:max_stocks]
    if not codes:
        raise RuntimeError("no active stocks available for fina_indicator refresh")

    output_dir = data_root / "tushare" / "fina_indicator"
    output_dir.mkdir(parents=True, exist_ok=True)
    stage_dir = _fina_refresh_stage(data_root, target, codes)
    data_stage = stage_dir / "data"
    empty_stage = stage_dir / "empty"
    data_stage.mkdir(parents=True, exist_ok=True)
    empty_stage.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    start_date = (target - pd.Timedelta(days=550)).strftime("%Y%m%d")
    end_date = target.strftime("%Y%m%d")
    completed_before = sum(
        (data_stage / f"{code.replace('.', '_')}.parquet").is_file()
        or (empty_stage / f"{code.replace('.', '_')}.empty").is_file()
        for code in codes
    )
    if completed_before:
        print(
            f"fina_indicator refresh resume: completed={completed_before}/{len(codes)}",
            flush=True,
        )
    if completed_before < len(codes) and _bulk_prefill_fina_indicator(
        pro, output_dir, data_stage, empty_stage, codes, target,
    ):
        print(
            f"fina_indicator VIP bulk refresh completed={len(codes)}/{len(codes)}",
            flush=True,
        )
    queried = 0
    for code in codes:
        stem = code.replace(".", "_")
        staged_path = data_stage / f"{stem}.parquet"
        empty_path = empty_stage / f"{stem}.empty"
        if staged_path.is_file() or empty_path.is_file():
            continue
        if queried:
            time.sleep(sleep_seconds)
        queried += 1
        exchange, digits = code.split(".", 1)
        ts_code = f"{digits}.{exchange.upper()}"
        incoming = None
        for attempt in range(3):
            try:
                incoming = pro.fina_indicator(
                    ts_code=ts_code, start_date=start_date, end_date=end_date,
                    fields=FINA_FIELDS,
                )
                break
            except Exception as exc:
                check_source_auth_error(exc)
                if attempt == 2:
                    errors.append(f"{code}:{type(exc).__name__}:{str(exc)[:120]}")
                else:
                    time.sleep(float(attempt + 1))
        if incoming is None:
            continue
        if not isinstance(incoming, pd.DataFrame):
            errors.append(f"{code}:invalid_response")
            continue
        if incoming.empty:
            _write_empty_marker(empty_path)
        else:
            normalised = _normalise_fina(incoming, code)
            if normalised.empty:
                errors.append(f"{code}:invalid_dates")
                continue
            output_path = output_dir / f"{stem}.parquet"
            if output_path.is_file():
                existing = pd.read_parquet(output_path)
                normalised = _normalise_fina(
                    pd.concat([existing, normalised], ignore_index=True), code,
                )
            atomic_write_parquet(normalised, staged_path)
        completed = completed_before + queried - len(errors)
        if completed % 250 == 0 or completed == len(codes):
            print(
                f"fina_indicator refresh progress: completed={completed}/{len(codes)}",
                flush=True,
            )
    if errors:
        raise RuntimeError(
            f"fina_indicator refresh failed for {len(errors)} stocks: {','.join(errors[:10])}"
        )
    missing = [
        code for code in codes
        if not (data_stage / f"{code.replace('.', '_')}.parquet").is_file()
        and not (empty_stage / f"{code.replace('.', '_')}.empty").is_file()
    ]
    if missing:
        raise RuntimeError(
            f"fina_indicator resumable stage is incomplete for {len(missing)} stocks: "
            f"{','.join(missing[:10])}"
        )

    max_pub_date = pd.NaT
    staged_files = list(data_stage.glob("*.parquet"))
    for staged in staged_files:
        frame = pd.read_parquet(staged, columns=["pub_date"])
        observed_pub = pd.to_datetime(frame["pub_date"], errors="coerce").max()
        if pd.notna(observed_pub):
            max_pub_date = observed_pub if pd.isna(max_pub_date) else max(max_pub_date, observed_pub)
    for staged in staged_files:
        os.replace(staged, output_dir / staged.name)

    payload = {
        "schema_version": "fina_indicator_raw_refresh/1.0",
        "status": "PASS",
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "through_date": str(target.date()),
        "complete": max_stocks is None,
        "requested_stock_count": len(codes),
        "nonempty_response_count": len(staged_files),
        "resumed_stock_count": completed_before,
        "max_pub_date": str(max_pub_date.date()) if pd.notna(max_pub_date) else None,
    }
    receipt_path = data_root / "tushare" / "fina_indicator_refresh_receipt.json"
    descriptor, temporary = tempfile.mkstemp(prefix=f".{receipt_path.name}.", dir=receipt_path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, receipt_path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    shutil.rmtree(stage_dir)
    return payload


def refresh_fina_indicator(
    pro: Any,
    data_root: Path,
    through_date: str,
    *,
    sleep_seconds: float = 0.13,
    max_stocks: int | None = None,
    skip_if_current: bool = False,
) -> dict[str, object]:
    """Refresh financial indicators atomically, resuming interrupted full sweeps."""
    receipt_path = data_root / "tushare" / "fina_indicator_refresh_receipt.json"
    if skip_if_current and _raw_receipt_is_current(receipt_path, through_date):
        return json.loads(receipt_path.read_text(encoding="utf-8"))
    with receipt_file_lock(receipt_path):
        if skip_if_current and _raw_receipt_is_current(receipt_path, through_date):
            return json.loads(receipt_path.read_text(encoding="utf-8"))
        return _refresh_fina_indicator_locked(
            pro,
            data_root,
            through_date,
            sleep_seconds=sleep_seconds,
            max_stocks=max_stocks,
            skip_if_current=skip_if_current,
        )


def _profile_slow_pit_datasets(project: Path, profile: RunConfig | Path) -> set[str]:
    config = profile if isinstance(profile, RunConfig) else load_config(profile, project_root=project)
    registry = build_registry(project)
    datasets: set[str] = set()
    for allocation in config.allocations:
        if not allocation.enabled or allocation.strategy_id not in registry:
            continue
        card = load_card(registry[allocation.strategy_id].card_path)
        datasets.update(
            canonical_dataset_id(str(source.get("logical_name", "")))
            for source in card.data_sources
        )
    return datasets & {"gdhs_daily", "fina_indicator"}


def _refresh_profile_slow_pit(
    project: Path, data_root: Path, profile: RunConfig | Path, through_date: str,
) -> None:
    datasets = _profile_slow_pit_datasets(project, profile)
    if not datasets:
        return
    token = _token(project)
    if not token:
        raise RuntimeError("TUSHARE_TOKEN is required for profile slow PIT refresh")
    from qdata.providers.daily_refresh import tushare_client
    if "gdhs_daily" in datasets:
        from short_alpha_admission_extensions.data_sources.gdhs_refresh import refresh_gdhs

        result = refresh_gdhs(
            data_root, token=token, refresh=True, through_date=through_date, skip_if_current=True,
        )
        print(f"profile PIT: gdhs_daily status={result.status}", flush=True)
    if "fina_indicator" in datasets:
        payload = refresh_fina_indicator(
            tushare_client(token, timeout=60), data_root, through_date, skip_if_current=True,
        )
        print(
            f"profile PIT: fina_indicator status={payload['status']} "
            f"stocks={payload['requested_stock_count']}", flush=True,
        )


def _valid_namechange_history(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        frame = pd.read_parquet(
            path, columns=["stock_code", "name", "start_date", "end_date", "ann_date"],
        )
    except Exception:
        return False
    start = pd.to_datetime(frame["start_date"], errors="coerce")
    end = pd.to_datetime(frame["end_date"], errors="coerce")
    announced = pd.to_datetime(frame["ann_date"], errors="coerce")
    expected_code = path.name.split(".parquet", 1)[0].replace("_", ".")
    return bool(
        not frame.empty
        and frame["name"].notna().all()
        and frame["stock_code"].astype(str).eq(expected_code).all()
        and start.notna().all()
        and announced.notna().all()
        and announced.le(start).all()
        and (end.isna() | end.ge(start)).all()
        and not frame.assign(_start=start).duplicated(["stock_code", "_start", "name"]).any()
    )


def _normalise_namechange_history(frame: pd.DataFrame, stock_code: str) -> pd.DataFrame:
    """Canonicalise vendor history without treating optional ann_date as a leak.

    Tushare omits ``ann_date`` on some older name changes.  ``start_date`` is
    the exchange-effective date and is therefore the conservative first usable
    date for the ST flag.  Preserve an explicit marker when that fallback is
    required instead of accepting an unaudited null timestamp.
    """
    out = frame.copy()
    out["stock_code"] = stock_code
    start = pd.to_datetime(out.get("start_date"), errors="coerce")
    announced = pd.to_datetime(out.get("ann_date"), errors="coerce")
    out["ann_date_imputed"] = announced.isna()
    announced = announced.fillna(start)
    out["start_date"] = start.dt.strftime("%Y%m%d")
    out["ann_date"] = announced.dt.strftime("%Y%m%d")
    return out


def _refresh_stock_basic(pro: Any, data_root: Path) -> pd.DataFrame:
    """Refresh the security master before resolving per-stock PIT inputs."""
    frames: list[pd.DataFrame] = []
    fields = (
        "ts_code,symbol,name,area,industry,fullname,enname,cnspell,market,"
        "exchange,curr_type,list_status,list_date,delist_date,is_hs,act_name,act_ent_type"
    )
    for status in ("L", "D", "P"):
        frame = pro.stock_basic(exchange="", list_status=status, fields=fields)
        if isinstance(frame, pd.DataFrame) and not frame.empty:
            frames.append(frame.copy())
    if not frames:
        raise RuntimeError("Tushare stock_basic returned no auditable rows")
    master = pd.concat(frames, ignore_index=True).drop_duplicates("ts_code", keep="first")
    master["stock_code"] = master["ts_code"].map(normalize_stock_code)
    master = master.dropna(subset=["stock_code"]).sort_values("stock_code").reset_index(drop=True)
    path = data_root / "tushare" / "stock_basic" / "static.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_parquet(master, path)
    return master


def _stock_codes_for_refresh_dates(
    data_root: Path, dates: list[str], master: pd.DataFrame | None = None,
) -> list[str]:
    codes: set[str] = set()
    for date in dates:
        path = data_root / "daily_refresh" / "stock_daily" / f"trade_date={date}.parquet"
        if not path.is_file():
            continue
        frame = pd.read_parquet(path, columns=["stock_code"])
        codes.update(
            code for code in frame["stock_code"].map(normalize_stock_code).dropna()
            if code
        )
    if master is not None and dates and not master.empty:
        earliest, latest = pd.Timestamp(min(dates)), pd.Timestamp(max(dates))
        listed = pd.to_datetime(
            master.get("list_date", pd.Series(pd.NaT, index=master.index)),
            format="%Y%m%d", errors="coerce",
        )
        delisted = pd.to_datetime(
            master.get("delist_date", pd.Series(pd.NaT, index=master.index)),
            format="%Y%m%d", errors="coerce",
        )
        active = listed.le(latest) & (delisted.isna() | delisted.ge(earliest))
        codes.update(master.loc[active, "stock_code"].dropna().astype(str))
    return sorted(codes)


def _bulk_prefill_namechange(
    pro: Any,
    output_dir: Path,
    missing: list[str],
    *,
    through_year: int | None = None,
) -> int:
    """Prefill PIT namechange history via date-chunked bulk calls (~15 calls vs 5,900)."""
    end_year = through_year or pd.Timestamp.now().year
    windows = [("19900101", "19991231")] + [
        (f"{year}0101", f"{min(year + 1, end_year)}1231")
        for year in range(2000, end_year + 1, 2)
    ]
    frames: list[pd.DataFrame] = []
    for start_date, end_date in windows:
        try:
            frame = pro.namechange(
                start_date=start_date,
                end_date=end_date,
                fields="ts_code,name,start_date,end_date,ann_date,change_reason",
            )
        except Exception as exc:
            logging.getLogger(__name__).warning("bulk namechange prefill failed (%s): %s", type(exc).__name__, exc)
            return 0
        if isinstance(frame, pd.DataFrame) and not frame.empty:
            frames.append(frame)
    if not frames:
        return 0
    combined = pd.concat(frames, ignore_index=True)
    if "ts_code" not in combined.columns:
        return 0
    combined["stock_code"] = combined["ts_code"].map(normalize_stock_code)
    missing_set = set(missing)
    combined = combined.loc[combined["stock_code"].isin(missing_set)].copy()
    if combined.empty:
        return 0
    repaired = 0
    for code, group in combined.groupby("stock_code", sort=False):
        path = output_dir / f"{code.replace('.', '_')}.parquet"
        normalised = _normalise_namechange_history(group.drop(columns=["stock_code"]), str(code))
        normalised = normalised.drop_duplicates(["stock_code", "start_date", "name"], keep="last")
        writing = path.with_suffix(path.suffix + ".writing")
        try:
            atomic_write_parquet(normalised, writing)
            if _valid_namechange_history(writing):
                os.replace(writing, path)
                repaired += 1
            else:
                writing.unlink(missing_ok=True)
        except Exception:
            writing.unlink(missing_ok=True)
    return repaired


def _refresh_missing_namechange(
    pro: Any,
    data_root: Path,
    codes: list[str],
    *,
    max_workers: int = 1,
    sleep_seconds: float = 0.13,
) -> int:
    """Atomically fetch every missing/invalid PIT name history in ``codes``."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    output_dir = data_root / "tushare" / "namechange"
    output_dir.mkdir(parents=True, exist_ok=True)
    missing = [
        code for code in codes
        if not _valid_namechange_history(output_dir / f"{code.replace('.', '_')}.parquet")
    ]
    if not missing:
        return 0
    repaired = 0
    if len(missing) > 50:
        repaired += _bulk_prefill_namechange(pro, output_dir, missing)
        missing = [
            code for code in missing
            if not _valid_namechange_history(output_dir / f"{code.replace('.', '_')}.parquet")
        ]
        if not missing:
            return repaired

    def _fetch_one(code: str, delay_first: bool) -> tuple[str, str | None]:
        path = output_dir / f"{code.replace('.', '_')}.parquet"
        exchange, digits = code.split(".", 1)
        ts_code = f"{digits}.{exchange.upper()}"
        frame = None
        last_err: str | None = None
        for attempt in range(3):
            if delay_first or attempt > 0:
                time.sleep(sleep_seconds if attempt == 0 else 1.0 * attempt)
            try:
                frame = pro.namechange(
                    ts_code=ts_code,
                    fields="ts_code,name,start_date,end_date,ann_date,change_reason",
                )
                last_err = None
                break
            except Exception as exc:
                check_source_auth_error(exc)
                last_err = f"{code}:{type(exc).__name__}:{str(exc)[:120]}"
        if last_err is not None:
            return code, last_err
        if not isinstance(frame, pd.DataFrame) or frame.empty:
            return code, f"{code}:empty_response"
        normalised = _normalise_namechange_history(frame, code)
        writing = path.with_suffix(path.suffix + ".writing")
        try:
            atomic_write_parquet(normalised, writing)
            if not _valid_namechange_history(writing):
                raise ValueError("invalid_history")
            os.replace(writing, path)
        except Exception as exc:
            writing.unlink(missing_ok=True)
            return code, f"{code}:{type(exc).__name__}"
        return code, None

    errors: list[str] = []
    workers = max(1, int(max_workers))
    if workers == 1:
        for idx, code in enumerate(missing):
            _, err = _fetch_one(code, delay_first=idx > 0)
            if err:
                errors.append(err)
            else:
                repaired += 1
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_fetch_one, code, True) for code in missing]
            for fut in as_completed(futs):
                _, err = fut.result()
                if err:
                    errors.append(err)
                else:
                    repaired += 1
    if errors:
        examples = ",".join(errors[:10])
        raise RuntimeError(f"PIT namechange refresh failed for {len(errors)} stocks: {examples}")
    return repaired


def _sync_pit_dependencies(
    pro: Any, data_root: Path, dates: list[str], *, max_workers: int = 4,
) -> int:
    master = _refresh_stock_basic(pro, data_root)
    codes = _stock_codes_for_refresh_dates(data_root, dates, master)
    return _refresh_missing_namechange(pro, data_root, codes, max_workers=max_workers)


def _completed_open_dates(data_root: Path, through_date: str, *, now: pd.Timestamp | None = None) -> list[str]:
    """Return exchange-open dates that are safe for after-close publication."""
    target = pd.Timestamp(through_date).normalize()
    current = now or pd.Timestamp.now(tz="Asia/Shanghai")
    current_local = current.tz_convert("Asia/Shanghai") if current.tzinfo else current.tz_localize("Asia/Shanghai")
    today = current_local.tz_localize(None).normalize()
    if target > today:
        raise ValueError(f"backfill target is in the future: {target.date()}")
    # Daily paper sources are treated as complete only after the established
    # T_AFTER_CLOSE_POLICY cutoff. Never publish a partial same-day snapshot.
    safe_target = target
    if target == today and current_local.hour < 20:
        safe_target = target - pd.Timedelta(days=1)
    path = data_root / "tushare" / "trade_cal" / "all.parquet"
    if not path.exists():
        raise FileNotFoundError(f"trade calendar is missing: {path}")
    calendar = pd.read_parquet(path)
    dates = pd.to_datetime(calendar["trade_date"], errors="coerce").dt.normalize()
    opened = pd.to_numeric(calendar["is_open"], errors="coerce").eq(1)
    return [
        date.strftime("%Y-%m-%d")
        for date in sorted(dates.loc[opened & dates.le(safe_target)].dropna().unique())
    ]


def _missing_receipt_dates(
    data_root: Path,
    dates: list[str],
    datasets: tuple[str, ...],
    *,
    backfill_start: str | None = None,
) -> list[str]:
    path = data_root / "source_publish_times.json"
    try:
        ledger = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, json.JSONDecodeError):
        ledger = {}
    configured_cutover = str(
        backfill_start
        or ledger.get("backfill_start_date")
        or os.environ.get("SAA_BACKFILL_START_DATE", "")
    )[:10]
    observed_receipt_dates = [
        str(date)[:10]
        for dataset_payload in ledger.get("datasets", {}).values()
        for date in dataset_payload.get("by_trade_date", {})
    ]
    if configured_cutover:
        lower_bound = configured_cutover
    elif observed_receipt_dates:
        # The first real receipt is the migration boundary. Include it so a
        # damaged exact-date entry behind ``latest`` is detected and repaired.
        lower_bound = min(observed_receipt_dates)
    else:
        raise RuntimeError(
            "backfill receipt ledger is empty; set --backfill-start or "
            "SAA_BACKFILL_START_DATE to bound the bootstrap"
        )
    eligible_dates = [date for date in dates if date >= lower_bound]
    missing = []
    for date in eligible_dates:
        if any(
            not (receipt := receipt_for(ledger, dataset_id, date))
            or receipt.get("status") not in {"PASS", "WARN"}
            for dataset_id in datasets
        ):
            missing.append(date)
    return missing


def _record_lhb_alert(project: Path, release: Path, trade_date: str) -> None:
    status_path = release / "source_status.csv"
    if not status_path.is_file():
        return
    board = pd.read_csv(status_path)
    rows = board.loc[board.get("dataset_id", pd.Series(dtype=str)).eq("lhb_detail_summary")].copy()
    if rows.empty:
        return
    unhealthy = rows.loc[~rows["status"].eq("PASS")]
    alert_dir = Path(os.environ.get("SAA_ALERT_DIR", canonical_output_root(project) / "alerts"))
    alert_dir.mkdir(parents=True, exist_ok=True)
    path = alert_dir / f"lhb_data_{pd.Timestamp(trade_date):%Y%m%d}.json"
    payload = {
        "schema_version": "short_alpha_alert/1.0",
        "trade_date": str(pd.Timestamp(trade_date).date()),
        "stage": "lhb_source",
        "status": "OPEN" if not unhealthy.empty else "RECOVERED",
        "message": (
            "LHB source is unconfirmed or stale; the LHB sleeve must not emit orders."
            if not unhealthy.empty else "LHB source refreshed and confirmed."
        ),
        "release": str(release),
        "source_rows": rows[["status", "reason", "row_count"]].to_dict(orient="records"),
    }
    atomic_write_json(path, payload, indent=2, sort_keys=False)


def run_runtime_refresh(
    project: Path,
    data_root: Path,
    profile: RunConfig,
    trade_date: str,
    settings: RefreshConfig,
) -> dict[str, object]:
    """Execute the v2 Python-config refresh service without CLI recursion."""
    project = project.resolve()
    data_root = data_root.resolve()
    root = data_root.parent
    action = settings.action
    if action == "verify":
        health, snapshot = verify_release(root, project, profile, trade_date)
        return {
            "status": "DATA_BLOCKED" if health.empty or health.status.eq("BLOCK").any() else "DATA_READY",
            "health": health,
            "snapshot": snapshot,
        }
    if action == "publish":
        release = publish_existing_release(root, project, profile, trade_date)
        manifest = json.loads((release / "manifest.json").read_text(encoding="utf-8"))
        _record_lhb_alert(project, release, trade_date)
        return {"status": manifest["status"], "release": release}
    if action == "rebuild_gdhs":
        token = _token(project)
        if not token:
            raise RuntimeError("TUSHARE_TOKEN is required for GDHS refresh")
        from short_alpha_admission_extensions.data_sources.gdhs_refresh import refresh_gdhs
        result = refresh_gdhs(
            data_root, token=token, refresh=True, through_date=trade_date,
            skip_if_current=settings.skip_if_current,
            max_stocks=settings.max_stocks,
            sleep_seconds=settings.sleep_seconds,
            min_free_gib=settings.min_free_gib,
        )
        return {"status": result.status, "output": result.output_path}
    if action == "rebuild_fundamentals":
        token = _token(project)
        if not token:
            raise RuntimeError("TUSHARE_TOKEN is required for fundamentals refresh")
        from qdata.providers.daily_refresh import tushare_client
        payload = refresh_fina_indicator(
            tushare_client(token, timeout=60), data_root, trade_date,
            sleep_seconds=settings.sleep_seconds,
            max_stocks=settings.max_stocks,
            skip_if_current=settings.skip_if_current,
        )
        return {"status": str(payload.get("status", "FAILED")), "details": payload}

    registry = build_registry(project)
    profile_datasets: set[str] = set()
    for alloc in profile.allocations:
        if alloc.enabled and alloc.strategy_id in registry:
            card = load_card(registry[alloc.strategy_id].card_path)
            profile_datasets.update(
                canonical_dataset_id(str(src.get("logical_name", "")))
                for src in card.data_sources
            )
    selected = tuple(
        ds
        for ds in (CORE_DATASETS + EXTENDED_DATASETS)
        if ds not in {"lhb_detail_summary", "repurchase"} or ds in profile_datasets
    )
    token = _token(project)
    if not token:
        raise RuntimeError("TUSHARE_TOKEN is required for daily data refresh")
    try:
        from qdata.providers.daily_refresh import tushare_client
    except ModuleNotFoundError as exc:
        raise RuntimeError("the optional 'tushare' dependency is required") from exc
    tushare = TushareDailySource(tushare_client(token, timeout=60))
    routes = {
        dataset: tushare
        for dataset in selected
        if dataset != "lhb_detail_summary"
    }
    if "lhb_detail_summary" in selected:
        routes["lhb_detail_summary"] = AkshareLHBSource()
    refresher = DailyRefresh(root, RoutedSource(routes), data_root=data_root)
    candidates = _completed_open_dates(data_root, trade_date)
    effective_start = settings.backfill_start or profile.start
    if settings.resume:
        dates = _missing_receipt_dates(
            data_root,
            candidates,
            selected,
            backfill_start=effective_start,
        )
    else:
        dates = [d for d in candidates if d >= effective_start]
    if not dates:
        target = candidates[-1] if candidates else trade_date
        if settings.refresh_slow_sources_if_stale:
            _refresh_profile_slow_pit(project, data_root, profile, target)
        if settings.publish:
            release = publish_existing_release(root, project, profile, target)
            manifest = json.loads((release / "manifest.json").read_text(encoding="utf-8"))
            _record_lhb_alert(project, release, target)
            out: dict[str, object] = {"status": manifest["status"], "release": release, "dates": []}
            if manifest.get("status") != "DATA_READY":
                status_csv = release / "source_status.csv"
                if status_csv.is_file():
                    board = pd.read_csv(status_csv)
                    bad = board[board["status"] == "BLOCK"] if "status" in board.columns else pd.DataFrame()
                    out["release_blocked_rows"] = bad[["strategy_id", "dataset_id", "reason"]].head(15).to_dict(orient="records")
            return out
        if settings.verify:
            health, snapshot = verify_release(root, project, profile, target)
            return {
                "status": "DATA_BLOCKED" if health.empty or health.status.eq("BLOCK").any() else "DATA_READY",
                "health": health,
                "snapshot": snapshot,
                "dates": [],
            }
        return {"status": "DATA_READY", "dates": []}
    _sync_pit_dependencies(tushare.pro, data_root, dates)
    target = candidates[-1] if candidates else max(dates)
    if settings.refresh_slow_sources_if_stale:
        _refresh_profile_slow_pit(project, data_root, profile, target)
    releases: list[str] = []
    for date_value in dates:
        refresh_result = refresher.run(date_value, datasets=selected, publish=settings.publish)
        if refresh_result.status != "DATA_READY":
            blocked_datasets: list[dict[str, object]] = []
            source_status = getattr(refresh_result, "source_status", None)
            if isinstance(source_status, pd.DataFrame) and not source_status.empty:
                for row in source_status.itertuples(index=False):
                    if str(getattr(row, "status", "")) != "PASS":
                        blocked_datasets.append({
                            "dataset_id": str(getattr(row, "dataset_id", "")),
                            "status": str(getattr(row, "status", "")),
                            "reason": str(getattr(row, "reason", "")),
                        })
            else:
                for r in getattr(refresh_result, "results", ()):
                    if getattr(r, "status", "") != "PASS":
                        blocked_datasets.append({
                            "dataset_id": r.dataset_id,
                            "status": r.status,
                            "reason": r.reason,
                        })
            return {
                "status": "DATA_BLOCKED",
                "dates": dates,
                "failed_date": date_value,
                "blocked_datasets": blocked_datasets,
            }
        if settings.publish:
            release = publish_existing_release(root, project, profile, date_value)
            manifest = json.loads((release / "manifest.json").read_text(encoding="utf-8"))
            _record_lhb_alert(project, release, date_value)
            if manifest.get("status") != "DATA_READY":
                blocked_rows: list[dict[str, object]] = []
                status_csv = release / "source_status.csv"
                if status_csv.is_file():
                    board = pd.read_csv(status_csv)
                    bad = board[board["status"] == "BLOCK"] if "status" in board.columns else pd.DataFrame()
                    blocked_rows = bad[["strategy_id", "dataset_id", "reason"]].head(15).to_dict(orient="records")
                return {
                    "status": "DATA_BLOCKED",
                    "dates": dates,
                    "failed_date": date_value,
                    "release_blocked_rows": blocked_rows,
                }
            releases.append(str(release))
        elif settings.verify:
            health, _ = verify_release(root, project, profile, date_value)
            if health.empty or health.status.eq("BLOCK").any():
                return {
                    "status": "DATA_BLOCKED",
                    "dates": dates,
                    "failed_date": date_value,
                }
    return {"status": "DATA_READY", "dates": dates, "releases": releases}
