from __future__ import annotations

"""Immutable, profile-aware data-release manifests for paper trading."""

import json
import os
import shutil
import uuid
import hashlib
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.data import normalize_stock_code
from short_alpha_admission.artifacts.store import write_json
from short_alpha_admission.config.card_loader import load_card
from short_alpha_admission.config.runtime import (
    RunConfig, config_payload, config_sha256, load_config,
)
from short_alpha_admission.market_data import local_provider_from_config
from short_alpha_admission.infrastructure.paths import data_release_root
from short_alpha_admission.infrastructure.files import atomic_write_csv, atomic_write_text, read_json_dict, sha256_file
from short_alpha_admission.plugins.registry import resolve_registry
from short_alpha_admission.market_data.contracts import validate_moneyflow_units
from short_alpha_admission.data.health import scan_unadjusted_price_jumps, source_health, validate_stock_daily_contract
from short_alpha_admission.contracts.status import (
    PreflightStatus, derive_overall_status, validate_stage_state,
)


_MANDATORY_DAILY_DATASETS = (
    "trade_calendar", "stock_daily", "stk_limit", "st_flags_pit", "daily_basic", "moneyflow",
    "benchmark_csi1000", "option_pcr",
)


def _text_sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _mandatory_daily_health(provider, date: str) -> pd.DataFrame:
    """Verify the pipeline inputs independently of individual strategy cards."""
    from short_alpha_admission.market_data import DataRequest

    universe = provider.universe("csi1000", date)
    rows: list[dict[str, object]] = []
    for dataset_id in _MANDATORY_DAILY_DATASETS:
        request = DataRequest.build(
            start=date, end=date,
            stock_codes=universe if dataset_id in {"stock_daily", "stk_limit", "st_flags_pit", "daily_basic", "moneyflow"} else None,
        )
        try:
            frame = provider.read(dataset_id, request)
            if frame.empty:
                status, reason, coverage = "BLOCK", "mandatory_source_empty", 0.0
            else:
                max_date = pd.to_datetime(frame.get("trade_date"), errors="coerce").max()
                if dataset_id in {"stock_daily", "stk_limit", "st_flags_pit", "daily_basic", "moneyflow"} and universe and "stock_code" in frame:
                    required_codes = {
                        normalize_stock_code(code) for code in universe if normalize_stock_code(code)
                    }
                    available_codes = {
                        normalize_stock_code(code)
                        for code in frame["stock_code"].dropna()
                        if normalize_stock_code(code)
                    }
                    coverage = len(required_codes & available_codes) / len(required_codes) if required_codes else 0.0
                else:
                    coverage = 1.0
                required_columns = {
                    "stock_daily": ("open", "high", "low", "close", "volume_shares", "amount_cny"),
                    "stk_limit": ("up_limit", "down_limit"),
                    "st_flags_pit": ("is_st_pit",),
                    "daily_basic": ("circ_mv_cny", "turnover_rate_f_pct"),
                    "moneyflow": ("net_mf_amount_cny",),
                    "benchmark_csi1000": ("close", "daily_return"),
                    "option_pcr": ("pcr_volume",),
                }.get(dataset_id, ())
                missing_required = [
                    column for column in required_columns
                    if column not in frame
                    or frame[column].isna().all()
                    or (len(frame) > 0 and float(frame[column].isna().mean()) > 0.05)
                ]
                if dataset_id == "stock_daily" and "pct_change" in frame.columns and frame["pct_change"].isna().mean() > 0.05:
                    missing_required.append("pct_change")
                if dataset_id == "daily_basic":
                    for val_col in ("pb", "pe_ttm"):
                        if val_col in frame.columns and frame[val_col].isna().all():
                            missing_required.append(val_col)
                integrity_issue: str | None = None
                if "stock_code" in frame.columns and "trade_date" in frame.columns:
                    if frame["stock_code"].isna().any() or frame["trade_date"].isna().any():
                        integrity_issue = "mandatory_null_primary_key"
                    elif frame.duplicated(["stock_code", "trade_date"]).any():
                        integrity_issue = "mandatory_duplicate_primary_key"
                if integrity_issue is None and dataset_id == "stock_daily":
                    ohlc = {c: pd.to_numeric(frame[c], errors="coerce") for c in ("open", "high", "low", "close") if c in frame}
                    if len(ohlc) < 4 or (
                        any(
                            (frame[c].notna() & s.isna()).any()
                            or (~np.isfinite(s.dropna())).any()
                            or (s.dropna() <= 0).any()
                            for c, s in ohlc.items()
                        )
                        or (ohlc["high"] < ohlc["low"]).fillna(False).any()
                    ):
                        integrity_issue = "mandatory_invalid_ohlc"
                    else:
                        contract_report = validate_stock_daily_contract(frame)
                        if not contract_report.get("passed", True):
                            raw_issues = contract_report.get("issues", [])
                            issues = raw_issues if isinstance(raw_issues, list) else [raw_issues]
                            integrity_issue = "mandatory_stock_daily_contract:" + ",".join(str(x) for x in issues[:3])
                        elif "trade_date" in frame.columns and frame["trade_date"].nunique() >= 2:
                            jumps = scan_unadjusted_price_jumps(frame)
                            if not jumps.empty:
                                integrity_issue = f"mandatory_unadjusted_price_jump:{len(jumps)}"
                elif integrity_issue is None and dataset_id == "moneyflow":
                    mf_issues = validate_moneyflow_units(frame)
                    if mf_issues:
                        integrity_issue = "mandatory_invalid_moneyflow_units:" + ",".join(mf_issues[:3])

                if pd.isna(max_date) or max_date < pd.Timestamp(date):
                    status, reason = "BLOCK", "mandatory_source_stale"
                elif coverage < 0.95:
                    status, reason = "BLOCK", f"mandatory_coverage_below_95pct:{coverage:.3f}"
                elif missing_required:
                    status, reason = "BLOCK", "mandatory_required_values_missing:" + ",".join(missing_required)
                elif integrity_issue is not None:
                    status, reason = "BLOCK", integrity_issue
                else:
                    status, reason = "PASS", "current_trade_date_present"
            rows.append({
                "strategy_id": "__daily_release__", "dataset_id": dataset_id,
                "logical_name": dataset_id, "trade_date": date, "status": status,
                "reason": reason, "row_count": int(len(frame)), "coverage_ratio": coverage,
            })
        except ModuleNotFoundError:
            raise
        except Exception as exc:
            rows.append({
                "strategy_id": "__daily_release__", "dataset_id": dataset_id,
                "logical_name": dataset_id, "trade_date": date, "status": "BLOCK",
                "reason": f"mandatory_read_error:{type(exc).__name__}", "row_count": 0, "coverage_ratio": 0.0,
            })
    return pd.DataFrame(rows)


def _resolved_config(project_root: Path, source: RunConfig | Path) -> tuple[RunConfig, str, str]:
    if isinstance(source, RunConfig):
        return source, config_sha256(source), str(source.extra.get("config_id", "python_config"))
    path = Path(source).resolve()
    return load_config(path, project_root=project_root), sha256_file(path), path.name


def profile_requirements(project_root: Path, profile: RunConfig | Path) -> tuple[RunConfig, list, list]:
    config, _identity, _config_id = _resolved_config(project_root, profile)
    ids = [item.strategy_id for item in config.allocations if item.is_runnable]
    if not ids:
        ids = [item.strategy_id for item in config.allocations if item.enabled]
    specs = resolve_registry(project_root, ids)
    cards = [load_card(spec.card_path) for spec in specs]
    return config, specs, cards


def verify_release(root: Path, project_root: Path, profile: RunConfig | Path, trade_date: str) -> tuple[pd.DataFrame, dict]:
    config, specs, cards = profile_requirements(project_root, profile)
    provider = local_provider_from_config(root, project_root, config.data)
    date = pd.Timestamp(trade_date).strftime("%Y-%m-%d")
    # A failed event source should be visible in the release and trigger its
    # dedicated alert, while unrelated sleeves remain runnable.  The paper
    # runner evaluates the same health with the default BLOCK and skips only
    # the affected LHB strategy.
    health = pd.concat([
        _mandatory_daily_health(provider, date),
        source_health(provider, cards, date, event_missing_status="WARN"),
    ], ignore_index=True)
    # A DATA_READY receipt must also carry PIT publication evidence for
    # after-close sources.  Date coverage alone is not enough for an
    # immutable release that will be used by admission or forward paper.
    from short_alpha_admission.data.catalog import snapshot_sources
    pit_rows = []
    # ``SAA_DATA_ROOT`` can deliberately point outside an immutable release
    # or isolated candidate worktree.  Snapshot the same root the provider
    # reads, rather than the source checkout that invoked this command.
    snapshot_root = provider.data_root.parent
    for item in snapshot_sources(snapshot_root, cards, date, date, provider=provider):
        if item.status == "BLOCK":
            pit_rows.append({
                "strategy_id": "__daily_release__",
                "dataset_id": item.logical_name,
                "logical_name": item.logical_name,
                "trade_date": date,
                "status": "BLOCK",
                "reason": ";".join(item.issues),
                "row_count": item.file_count,
            })
    if pit_rows:
        health = pd.concat([health, pd.DataFrame(pit_rows)], ignore_index=True)
    snapshot = provider.snapshot()
    return health, snapshot


def publish_existing_release(root: Path, project_root: Path, profile: RunConfig | Path, trade_date: str) -> Path:
    """Publish a release manifest from already refreshed local sources.

    Data files are never modified here.  This command is the final gate after
    fetch/normalise work has completed in source staging.
    """
    date = pd.Timestamp(trade_date).strftime("%Y-%m-%d")
    health, snapshot = verify_release(root, project_root, profile, date)
    status = "DATA_READY" if not health.empty and not health.status.eq("BLOCK").any() else "DATA_BLOCKED"
    preflight_status = PreflightStatus.READY.value if status == "DATA_READY" else PreflightStatus.BLOCKED.value
    config, identity_sha256, config_id = _resolved_config(project_root, profile)
    is_python_config = isinstance(profile, RunConfig)
    release_root = data_release_root(project_root)
    # Two profiles may legitimately run against the same T-day market data
    # (formal and candidate books).  A date-only receipt made the second
    # publication supersede the first and broke the other book's forward gate.
    # Keep each immutable evidence receipt in its own profile-hash namespace.
    date_root = release_root / f"trade_date={date}"
    namespace = f"config={identity_sha256}" if is_python_config else f"profile={identity_sha256}"
    final = date_root / namespace
    staging = release_root / ".staging" / f"trade_date={date}" / f"{namespace}.{os.getpid()}.{uuid.uuid4().hex[:12]}"
    health_csv = health.to_csv(index=False)
    health_sha256 = _text_sha256(health_csv)
    read_set = sorted(snapshot.get("source_files", []), key=lambda item: str(item.get("path", "")))
    read_set_sha256 = _text_sha256(json.dumps(read_set, ensure_ascii=False, sort_keys=True, allow_nan=False))
    if final.exists():
        manifest = read_json_dict(final / "manifest.json", default={}) if (final / "manifest.json").exists() else {}
        same_identity = (
            manifest.get("schema_version") == ("data_release/2.0" if is_python_config else "data_release/1.2")
            and manifest.get("status") == status
            and manifest.get("config_sha256", manifest.get("profile_sha256")) == identity_sha256
        )
        existing_health = final / "source_status.csv"
        same_evidence = (
            existing_health.exists()
            and sha256_file(existing_health) == health_sha256
        )
        same_read_set = manifest.get("read_set_sha256") == read_set_sha256
        if same_identity and same_evidence and same_read_set:
            return final
        replace_blocked = (
            manifest.get("schema_version") in {"data_release/1.2", "data_release/2.0"}
            and manifest.get("status") == "DATA_BLOCKED"
            and status == "DATA_READY"
        )
        evidence_changed = same_identity and (not same_evidence or not same_read_set)
        if replace_blocked or evidence_changed:
            # A blocked release is superseded when a later retry genuinely
            # becomes ready. A same-status release is superseded when source
            # evidence changes (for example LHB WARN -> PASS).
            suffix = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            recovery = (
                release_root / ".superseded_release_artifacts"
                / f"trade_date={date}.config={identity_sha256[:12]}.{suffix}"
            )
            recovery.parent.mkdir(parents=True, exist_ok=True)
            if recovery.exists():
                raise FileExistsError(f"superseded release artifact already preserved: {recovery}")
            final.rename(recovery)
        else:
            raise FileExistsError(f"release already exists with another status: {final}")
    staging.mkdir(parents=True, exist_ok=False)
    try:
        atomic_write_text(staging / "source_status.csv", health_csv)
        coverage = pd.DataFrame(snapshot.get("coverage", []))
        atomic_write_csv(coverage, staging / "coverage.csv")
        # The release is a content lock, not merely a timestamp.  Paper sessions
        # record this exact manifest and can reject a changed shared cache.
        write_json(staging / "read_set_manifest.json", {
            "schema_version": "data_release_read_set/1.0", "trade_date": date,
            "source_files": read_set,
            "read_set_sha256": read_set_sha256,
        })
        manifest = {
            "schema_version": "data_release/2.0" if is_python_config else "data_release/1.2",
            "status": status,
            "trade_date": date,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "config_id": config_id,
            "config_schema_version": "runtime_config/2.0" if is_python_config else config.schema_version,
            "config_sha256": identity_sha256,
            "resolved_config": config_payload(config) if is_python_config else None,
            "profile_path": None if isinstance(profile, RunConfig) else str(Path(profile).resolve()),
            "profile_sha256": None if is_python_config else identity_sha256,
            "provider_snapshot": snapshot,
            "source_status_sha256": health_sha256,
            "source_count": int(len(health)),
            "blocked_count": int(health.status.eq("BLOCK").sum()) if not health.empty else 0,
            "read_set_sha256": read_set_sha256,
            "read_set_file": "read_set_manifest.json",
            "preflight_status": preflight_status,
            # A data release is evidence for Preflight, not a strategy Run or a
            # Review.  Later stages therefore remain absent regardless of whether
            # the release itself is ready.
            "run_status": None,
            "review_decision": None,
            "overall_status": derive_overall_status(preflight_status, None, None),
        }
        validate_stage_state(
            manifest["preflight_status"], manifest["run_status"], manifest["review_decision"],
            allow_in_progress=True,
        )
        write_json(staging / "manifest.json", manifest)
        final.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging, final)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return final
