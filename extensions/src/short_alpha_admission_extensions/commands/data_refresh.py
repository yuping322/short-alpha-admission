#!/usr/bin/env python3
"""Refresh canonical daily data required by the forward paper book."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
import shutil
import tempfile
import time
from pathlib import Path

import pandas as pd

from short_alpha_admission.data import normalize_stock_code
from short_alpha_admission.config import load_config
from short_alpha_admission.config.card_loader import load_card
from short_alpha_admission.data.release import publish_existing_release, verify_release
from short_alpha_admission.infrastructure.paths import canonical_output_root, resolve_project_path
from short_alpha_admission.refresh import DailyRefresh
from short_alpha_admission.refresh.orchestrator import CORE_DATASETS, EXTENDED_DATASETS
from short_alpha_admission.refresh.sources import RoutedSource
from short_alpha_admission.refresh.receipts import receipt_file_lock, receipt_for
from short_alpha_admission.market_data.contracts import canonical_dataset_id
from short_alpha_admission.plugins.registry import build_registry
from short_alpha_admission_extensions.data_sources.refresh_sources import (
    AkshareLHBSource,
    AksharePCRSource,
    TushareDailySource,
)
from short_alpha_admission_extensions.resource_catalog import resource_path


def _run_gdhs(argv: list[str]) -> int:
    from short_alpha_admission_extensions.data_sources.gdhs_refresh import (
        DEFAULT_MIN_FREE_GIB,
        RATE_LIMIT_SLEEP,
        refresh_gdhs,
    )

    project = Path(os.environ.get("SAA_PROJECT_ROOT", Path.cwd())).expanduser().resolve()
    default_data_root = Path(os.environ.get("SAA_DATA_ROOT", project / "data")).expanduser().resolve()
    parser = argparse.ArgumentParser(prog="short-alpha-admission data-refresh gdhs")
    parser.add_argument("--data-root", type=Path, default=default_data_root)
    parser.add_argument("--refresh", action="store_true", help="refresh every stock from Tushare")
    parser.add_argument("--skip-download", action="store_true", help="rebuild only from the raw PIT cache")
    parser.add_argument("--without-top10", action="store_true", help="do not download or attach top-10 holders")
    parser.add_argument("--max-stocks", type=int, default=None, help="debug-only stock limit")
    parser.add_argument("--sleep", type=float, default=RATE_LIMIT_SLEEP)
    parser.add_argument("--through-date", help="cap the rebuilt panel at this trade date")
    parser.add_argument(
        "--skip-if-current", action="store_true",
        help="reuse an already validated atomic panel whose max trade date covers --through-date",
    )
    parser.add_argument(
        "--min-free-gib", type=float, default=DEFAULT_MIN_FREE_GIB,
        help="minimum free space required on the output volume before rebuilding",
    )
    args = parser.parse_args(argv)
    args.data_root = resolve_project_path(project, args.data_root)
    if not args.skip_download:
        token = _token(project)
        if not token:
            parser.error("TUSHARE_TOKEN is required in the environment or project .env")
        import tushare as ts
        ts.set_token(token)
    result = refresh_gdhs(
        args.data_root,
        refresh=args.refresh,
        skip_download=args.skip_download,
        without_top10=args.without_top10,
        max_stocks=args.max_stocks,
        sleep_seconds=args.sleep,
        through_date=args.through_date,
        skip_if_current=args.skip_if_current,
        min_free_gib=args.min_free_gib,
    )
    if result.daily is None:
        print(f"GDHS PIT panel already covers {args.through_date}; skip rebuild", flush=True)
        return 0
    daily = result.daily
    print(
        f"Done: {len(daily):,} rows, {daily.stock_code.nunique():,} stocks, "
        f"{daily.trade_date.min().date()} -> {daily.trade_date.max().date()}\n"
        f"Latest source announcement: {daily.source_ann_date.max().date()}\n"
        f"Output: {result.output_path}",
        flush=True,
    )
    return 0


def _token(project_root: Path) -> str:
    token = os.environ.get("TUSHARE_TOKEN", "").strip()
    if token:
        return token
    env = project_root / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == "TUSHARE_TOKEN":
                return value.strip().strip("'\"")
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
        }, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:20]
    return (
        data_root / "tushare" / ".fina_indicator_refresh"
        / f"through_date={target.date()}" / f"request={request_identity}"
    )


def _write_empty_marker(path: Path) -> None:
    temporary = path.with_suffix(path.suffix + ".writing")
    temporary.write_text("", encoding="utf-8")
    os.replace(temporary, path)


def _refresh_fina_indicator_locked(
    pro: object,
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
            temporary = staged_path.with_suffix(staged_path.suffix + ".writing")
            normalised.to_parquet(temporary, index=False)
            os.replace(temporary, staged_path)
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
            json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
        os.replace(temporary, receipt_path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    shutil.rmtree(stage_dir)
    return payload


def refresh_fina_indicator(
    pro: object,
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


def _run_fundamentals(argv: list[str]) -> int:
    project = Path(os.environ.get("SAA_PROJECT_ROOT", Path.cwd())).expanduser().resolve()
    default_data_root = Path(os.environ.get("SAA_DATA_ROOT", project / "data")).expanduser().resolve()
    parser = argparse.ArgumentParser(prog="short-alpha-admission data-refresh fundamentals")
    parser.add_argument("--data-root", type=Path, default=default_data_root)
    parser.add_argument("--through-date", required=True)
    parser.add_argument("--sleep", type=float, default=0.13)
    parser.add_argument("--max-stocks", type=int, default=None, help="debug-only stock limit")
    parser.add_argument("--skip-if-current", action="store_true")
    args = parser.parse_args(argv)
    token = _token(project)
    if not token:
        parser.error("TUSHARE_TOKEN is required in the environment or project .env")
    try:
        import tushare as ts
    except ModuleNotFoundError as exc:
        if exc.name != "tushare":
            raise
        parser.error("the optional 'tushare' dependency is required")
    payload = refresh_fina_indicator(
        ts.pro_api(token, timeout=60), resolve_project_path(project, args.data_root),
        args.through_date, sleep_seconds=args.sleep, max_stocks=args.max_stocks,
        skip_if_current=args.skip_if_current,
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2), flush=True)
    return 0


def _profile_slow_pit_datasets(project: Path, profile: Path) -> set[str]:
    config = load_config(profile, project_root=project)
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
    project: Path, data_root: Path, profile: Path, through_date: str,
) -> None:
    datasets = _profile_slow_pit_datasets(project, profile)
    if not datasets:
        return
    token = _token(project)
    if not token:
        raise RuntimeError("TUSHARE_TOKEN is required for profile slow PIT refresh")
    import tushare as ts

    ts.set_token(token)
    if "gdhs_daily" in datasets:
        from short_alpha_admission_extensions.data_sources.gdhs_refresh import refresh_gdhs

        result = refresh_gdhs(
            data_root, refresh=True, through_date=through_date, skip_if_current=True,
        )
        print(f"profile PIT: gdhs_daily status={result.status}", flush=True)
    if "fina_indicator" in datasets:
        payload = refresh_fina_indicator(
            ts.pro_api(token, timeout=60), data_root, through_date, skip_if_current=True,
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


def _refresh_stock_basic(pro: object, data_root: Path) -> pd.DataFrame:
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
    writing = path.with_suffix(path.suffix + ".writing")
    master.to_parquet(writing, index=False)
    os.replace(writing, path)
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


def _refresh_missing_namechange(pro: object, data_root: Path, codes: list[str]) -> int:
    """Atomically fetch every missing/invalid PIT name history in ``codes``."""
    output_dir = data_root / "tushare" / "namechange"
    output_dir.mkdir(parents=True, exist_ok=True)
    repaired = 0
    errors: list[str] = []
    request_index = 0
    for code in codes:
        path = output_dir / f"{code.replace('.', '_')}.parquet"
        if _valid_namechange_history(path):
            continue
        exchange, digits = code.split(".", 1)
        ts_code = f"{digits}.{exchange.upper()}"
        frame = None
        for attempt in range(3):
            request_index += 1
            if request_index > 1:
                time.sleep(0.13)
            try:
                frame = pro.namechange(
                    ts_code=ts_code,
                    fields="ts_code,name,start_date,end_date,ann_date,change_reason",
                )
                break
            except Exception as exc:
                if attempt == 2:
                    errors.append(f"{code}:{type(exc).__name__}:{str(exc)[:120]}")
                else:
                    time.sleep(1.0 * (attempt + 1))
        if frame is None:
            continue
        if not isinstance(frame, pd.DataFrame) or frame.empty:
            errors.append(f"{code}:empty_response")
            continue
        frame = _normalise_namechange_history(frame, code)
        writing = path.with_suffix(path.suffix + ".writing")
        try:
            frame.to_parquet(writing, index=False)
            if not _valid_namechange_history(writing):
                raise ValueError("invalid_history")
            os.replace(writing, path)
        except Exception as exc:
            writing.unlink(missing_ok=True)
            errors.append(f"{code}:{type(exc).__name__}")
            continue
        repaired += 1
    if errors:
        examples = ",".join(errors[:10])
        raise RuntimeError(f"PIT namechange refresh failed for {len(errors)} stocks: {examples}")
    return repaired


def _sync_pit_dependencies(pro: object, data_root: Path, dates: list[str]) -> int:
    master = _refresh_stock_basic(pro, data_root)
    codes = _stock_codes_for_refresh_dates(data_root, dates, master)
    return _refresh_missing_namechange(pro, data_root, codes)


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
    temporary = path.with_suffix(path.suffix + ".writing")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def _release(project: Path, root: Path, profile: Path, trade_date: str, *, publish: bool) -> int:
    if publish:
        release = publish_existing_release(root, project, profile, trade_date)
        manifest = json.loads((release / "manifest.json").read_text(encoding="utf-8"))
        _record_lhb_alert(project, release, trade_date)
        print(release)
        return 0 if manifest.get("status") == "DATA_READY" else 2
    health, _manifest = verify_release(root, project, profile, trade_date)
    print(health.to_csv(index=False), end="")
    return 2 if health.empty or health.status.eq("BLOCK").any() else 0


def main(argv: list[str] | None = None) -> int:
    if argv and argv[0] == "gdhs":
        return _run_gdhs(argv[1:])
    if argv and argv[0] == "fundamentals":
        return _run_fundamentals(argv[1:])
    project = Path(os.environ.get("SAA_PROJECT_ROOT", Path.cwd())).expanduser().resolve()
    data_root = Path(os.environ.get("SAA_DATA_ROOT", project / "data")).expanduser().resolve()
    root = data_root.parent
    parser = argparse.ArgumentParser(description="Refresh core daily paper data from Tushare")
    parser.add_argument(
        "command",
        choices=["refresh", "backfill", "verify", "publish-existing", "gdhs", "fundamentals"],
    )
    parser.add_argument("--trade-date", required=True)
    parser.add_argument("--only", help="comma-separated core datasets")
    parser.add_argument("--with-extended", action="store_true", help="also refresh PCR, CSI 500 and PIT industry membership")
    parser.add_argument("--profile", type=Path, default=resource_path("profiles", "forward_paper_daily_v9.yaml"))
    parser.add_argument("--resume", action="store_true", help="rerun safely after a partial failure; published T rows are merged idempotently")
    parser.add_argument(
        "--backfill-start",
        help="inclusive receipt-ledger cutover for a bounded bootstrap or gap audit",
    )
    args = parser.parse_args(argv)
    args.profile = resolve_project_path(project, args.profile)
    if args.command == "verify":
        return _release(project, root, args.profile, args.trade_date, publish=False)
    if args.command == "publish-existing":
        return _release(project, root, args.profile, args.trade_date, publish=True)
    selected = tuple(item.strip() for item in args.only.split(",") if item.strip()) if args.only else CORE_DATASETS + (EXTENDED_DATASETS if args.with_extended else ())
    invalid = sorted(set(selected) - set(CORE_DATASETS) - set(EXTENDED_DATASETS))
    if invalid:
        parser.error(f"unsupported core datasets: {', '.join(invalid)}")
    if set(selected) & {"lhb_detail_summary", "option_pcr"}:
        try:
            import akshare  # noqa: F401
        except ModuleNotFoundError as exc:
            if exc.name != "akshare":
                raise
            parser.error("the optional 'akshare' dependency is required for the selected datasets")
    tushare_datasets = set(selected) & ((set(CORE_DATASETS) | set(EXTENDED_DATASETS)) - {"lhb_detail_summary", "option_pcr"})
    routes = {}
    tushare = None
    if tushare_datasets:
        token = _token(project)
        if not token:
            parser.error("TUSHARE_TOKEN is required in the environment or project .env")
        try:
            import tushare as ts
        except ModuleNotFoundError as exc:
            if exc.name != "tushare":
                raise
            parser.error("the optional 'tushare' dependency is required for the selected datasets")
        # Tushare's default client timeout is effectively unbounded in some SDK
        # versions. Keep the source call bounded even before the scheduler's
        # process-level timeout is reached.
        tushare = TushareDailySource(ts.pro_api(token, timeout=60))
        routes.update({dataset: tushare for dataset in tushare_datasets})
    if "lhb_detail_summary" in selected:
        routes["lhb_detail_summary"] = AkshareLHBSource()
    if "industry_pit" in selected:
        routes["industry_pit"] = tushare
    if "option_pcr" in selected:
        routes["option_pcr"] = AksharePCRSource()
    refresher = DailyRefresh(root, RoutedSource(routes), data_root=data_root)
    dates = [args.trade_date]
    candidates: list[str] = []
    if args.command == "backfill":
        candidates = _completed_open_dates(data_root, args.trade_date)
        dates = _missing_receipt_dates(
            data_root, candidates, selected, backfill_start=args.backfill_start,
        )
        if not dates:
            if tushare is not None and "stock_daily" in selected:
                repaired = _sync_pit_dependencies(tushare.pro, data_root, candidates[-5:])
                print(f"backfill: repaired {repaired} PIT namechange histories", flush=True)
            target_date = candidates[-1] if candidates else args.trade_date
            _refresh_profile_slow_pit(project, data_root, args.profile, target_date)
            code = _release(project, root, args.profile, target_date, publish=True)
            if code:
                return code
            print(f"backfill: all selected datasets are current through {args.trade_date}")
            return 0
        print(f"backfill: refreshing {len(dates)} open dates: {','.join(dates)}", flush=True)
    # Resolve new listings and their fail-closed ST history before publishing
    # any daily receipt. This prevents an interrupted PIT repair from leaving
    # core data marked complete while its profile-aware release is absent.
    if tushare is not None and "stock_daily" in selected:
        repaired = _sync_pit_dependencies(tushare.pro, data_root, dates)
        print(f"PIT dependencies: repaired {repaired} namechange histories", flush=True)
    # Refresh slow announcement-driven sources once through the latest target
    # before publishing any profile-aware release.  This preserves per-date
    # release publication even when a later daily refresh fails and is resumed.
    target_date = candidates[-1] if candidates else max(dates)
    _refresh_profile_slow_pit(project, data_root, args.profile, target_date)
    for date in dates:
        result = refresher.run(date, datasets=selected, publish=True)
        print(result.source_status.to_csv(index=False), end="")
        print(f"status={result.status} artifact={result.output_dir}")
        if result.status != "DATA_READY":
            return 2
        code = _release(project, root, args.profile, date, publish=True)
        if code:
            return code
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
