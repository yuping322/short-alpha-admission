from __future__ import annotations

import fcntl
import json
import os
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import pandas as pd

from short_alpha_admission.artifacts.store import write_json
from short_alpha_admission.config.app import _read_trade_calendar_frame, resolve_trade_calendar_path
from short_alpha_admission.config import (
    AppConfig, app_config_payload, app_config_sha256, config_payload, config_sha256,
)
from short_alpha_admission.paper.evidence import session_artifact_issues
from short_alpha_admission.contracts.data_source import SourceAuthenticationError
from short_alpha_admission.contracts.portfolio_release import (
    apply_strategy_budget_release,
    load_portfolio_approval,
    load_portfolio_release,
)
from short_alpha_admission.infrastructure.files import atomic_write_text, read_json_dict, sha256_file
from short_alpha_admission.infrastructure.paths import canonical_output_root
from short_alpha_admission.plugins.configs import policy, run_config
from short_alpha_admission.workflows.data_refresh import run_refresh
from short_alpha_admission.workflows.paper import ensure_python_book, run_due_session
from short_alpha_admission.workflows.regime import run_regime_check
import html
from short_alpha_admission.workflows.paper import book_status


def latest_daily_manifest(project_root: Path) -> Path | None:
    root = canonical_output_root(project_root) / "daily"
    paths = sorted(root.glob("trade_date=*/manifest.json"))
    return paths[-1] if paths else None


def build_daily_review(
    project_root: Path,
    app: AppConfig,
    *,
    book_id: str | None = None,
    trade_date: str | None = None,
) -> Path:
    root = canonical_output_root(project_root)
    if trade_date is not None:
        trade_date = str(trade_date)[:10]
        dated_manifest = root / "daily" / f"trade_date={trade_date}" / "manifest.json"
        manifest_path = dated_manifest if dated_manifest.is_file() else None
    else:
        manifest_path = latest_daily_manifest(project_root)
        if manifest_path is not None:
            daily_manifest = read_json_dict(manifest_path, default={})
            trade_date = str(
                daily_manifest.get("trade_date")
                or manifest_path.parent.name.removeprefix("trade_date=")
            )
        else:
            trade_date = "latest"
    ids = [book_id or app.daily.portfolio_book]
    books = [book_status(root / "paper" / item) for item in ids]
    output = root / "reviews" / "daily" / f"trade_date={trade_date}"
    output.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "daily_review/1.0",
        "trade_date": trade_date,
        "daily_manifest": str(manifest_path) if manifest_path else None,
        "books": books,
        "continuity_policy": "LEGACY_AND_UNIFIED_NAV_MUST_NOT_BE_CHAINED",
    }
    write_json(output / "review.json", payload)
    row_parts: list[str] = []
    for row in books:
        cutover = row.get("cutover")
        cutover_status = cutover.get("status") if isinstance(cutover, dict) else None
        row_parts.append(
            "<tr>"
            + "".join(
                f"<td>{html.escape(str(value))}</td>"
                for value in (
                    row.get("book_id"),
                    row.get("status"),
                    row.get("config_id"),
                    row.get("session_count"),
                    row.get("last_trade_date"),
                    cutover_status,
                )
            )
            + "</tr>"
        )
    rows = "".join(row_parts)
    document = (
        f"<!doctype html><meta charset='utf-8'><title>Short Alpha Daily Review</title>\n"
        "<style>body{font:14px system-ui;margin:32px;color:#17242b}"
        "table{border-collapse:collapse}td,th{border:1px solid #ccd6da;padding:8px}"
        ".warning{background:#fff2cc;padding:12px}</style>\n"
        f"<h1>Daily Review · {html.escape(trade_date)}</h1>\n"
        "<p class='warning'>Cutover 边界：旧正式/候选 Book 与统一组合 Book 的 NAV、持仓和订单不得串联。</p>\n"
        "<table><thead><tr><th>Book</th><th>状态</th><th>配置</th>"
        f"<th>Session</th><th>最后日期</th><th>Cutover</th></tr></thead><tbody>{rows}</tbody></table>"
    )
    atomic_write_text(output / "index.html", document)
    return output / "index.html"


STATUSES = {"COMPLETE", "SKIPPED", "DEGRADED", "BLOCKED", "FAILED"}
EXIT_CODES = {"COMPLETE": 0, "SKIPPED": 0, "BLOCKED": 2, "DEGRADED": 3, "FAILED": 1}
_TRANSIENT_FETCH_REASONS = (
    "fetch_error:ConnectionError",
    "fetch_error:TimeoutError",
    "fetch_error:OSError",
    "fetch_error:URLError",
    "fetch_error:HTTPError",
    "fetch_error:RequestException",
    "fetch_error:ReadTimeout",
    "fetch_error:ConnectTimeout",
    "fetch_error:ChunkedEncodingError",
)


def _is_transient_refresh_block(refreshed: dict[str, object]) -> bool:
    if refreshed.get("status") == "COMPLETE":
        return False
    profiles = refreshed.get("profiles")
    if not isinstance(profiles, dict):
        return False
    for profile_result in profiles.values():
        if not isinstance(profile_result, dict):
            continue
        blocks = profile_result.get("blocked_datasets")
        if not isinstance(blocks, (list, tuple)):
            continue
        for block in blocks:
            if not isinstance(block, dict):
                continue
            reason = str(block.get("reason", ""))
            if any(reason.startswith(prefix) for prefix in _TRANSIENT_FETCH_REASONS):
                return True
    return False


def _runtime(profile_id: str, app: AppConfig):
    value = run_config(profile_id, project_root=app.paths.project_root)
    return replace(value, data=replace(value.data, root=str(app.paths.data_root)))


def market_status(data_root: Path, trade_date: str) -> str:
    path = resolve_trade_calendar_path(data_root)
    if path is None or not path.exists():
        return "UNKNOWN"
    try:
        frame = _read_trade_calendar_frame(path)
        rows = frame[pd.to_datetime(frame["trade_date"], errors="coerce").dt.date.eq(
            pd.Timestamp(trade_date).date()
        )]
    except Exception:
        return "UNKNOWN"
    if rows.empty:
        return "UNKNOWN"
    return "OPEN" if pd.to_numeric(rows["is_open"], errors="coerce").eq(1).any() else "CLOSED"


@contextmanager
def daily_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = path.open("a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(descriptor.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("daily workflow is already running") from exc
        descriptor.seek(0)
        descriptor.truncate()
        descriptor.write(json.dumps({
            "pid": os.getpid(), "started_at": datetime.now(timezone.utc).isoformat(),
        }, allow_nan=False))
        descriptor.flush()
        yield
    finally:
        fcntl.flock(descriptor.fileno(), fcntl.LOCK_UN)
        descriptor.close()


def retry(
    operation: Callable[[], object],
    app: AppConfig,
    *,
    timeout_seconds: float | None = None,
) -> object:
    last: Exception | None = None
    deadline = (time.monotonic() + float(timeout_seconds)) if timeout_seconds is not None else None
    for attempt in range(1, app.retry.max_attempts + 1):
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError(f"operation exceeded retry timeout ({timeout_seconds}s)") from last
        try:
            result = operation()
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError(f"operation exceeded retry timeout ({timeout_seconds}s)")
            return result
        except (TimeoutError, SourceAuthenticationError):
            raise
        except Exception as exc:
            last = exc
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError(f"operation exceeded retry timeout ({timeout_seconds}s)") from exc
            if attempt < app.retry.max_attempts and app.retry.delay_seconds:
                remaining = (deadline - time.monotonic()) if deadline is not None else app.retry.delay_seconds
                if deadline is not None and remaining <= 0:
                    raise TimeoutError(f"operation exceeded retry timeout ({timeout_seconds}s)") from exc
                time.sleep(min(app.retry.delay_seconds, remaining))
    if last is None:
        raise RuntimeError("retry completed without executing operation")
    raise last


def portfolio_session_check(session: Path, app: AppConfig) -> dict[str, object]:
    book_cfg_path = session.parent.parent / "book_config.json"
    if book_cfg_path.is_file():
        book_cfg = read_json_dict(book_cfg_path)
        frozen = book_cfg.get("execution_contract") or {}
        if "min_active_fill_ratio" in frozen and frozen["min_active_fill_ratio"] != app.paper.min_active_fill_ratio:
            raise RuntimeError("paper execution contract changed after book freeze; start a new book")
        if (
            "max_active_lot_too_small_ratio" in frozen
            and frozen["max_active_lot_too_small_ratio"] != app.paper.max_active_lot_too_small_ratio
        ):
            raise RuntimeError("paper execution contract changed after book freeze; start a new book")
    manifest = read_json_dict(session / "manifest.json")
    errors = []
    if manifest.get("status") != "COMPLETE":
        errors.append(f"session_status:{manifest.get('status')}")
    if (
        manifest.get("book_kind") == "FORWARD"
        and manifest.get("runtime_config_id") == app.daily.portfolio_profile
    ):
        if not isinstance(manifest.get("portfolio_release"), dict) or not manifest.get("portfolio_release"):
            errors.append("missing_portfolio_release")
        if not isinstance(manifest.get("portfolio_approval"), dict) or not manifest.get("portfolio_approval"):
            errors.append("missing_portfolio_approval")
    fills = pd.read_parquet(session / "fills.parquet")
    if not fills.empty:
        req_series = (
            fills["requested_notional"]
            if "requested_notional" in fills.columns
            else pd.Series(0.0, index=fills.index)
        )
        fill_series = (
            fills["filled_notional"]
            if "filled_notional" in fills.columns
            else pd.Series(0.0, index=fills.index)
        )
        requested = pd.to_numeric(req_series, errors="coerce").fillna(0.0).abs()
        filled = pd.to_numeric(fill_series, errors="coerce").fillna(0.0).abs()
        executable = requested.gt(1e-9)
        requested_total = float(requested[executable].sum())
        fill_ratio = float(filled[executable].sum() / requested_total) if requested_total else None
        reject_series = (
            fills["reject_reason"]
            if "reject_reason" in fills.columns
            else pd.Series("", index=fills.index)
        )
        rejects = reject_series.eq("LOT_TOO_SMALL")
        lot_ratio = float((rejects & executable).sum() / executable.sum()) if executable.any() else 0.0
        if fill_ratio is not None and fill_ratio < app.paper.min_active_fill_ratio:
            errors.append(f"portfolio_fill_ratio:{fill_ratio:.6f}")
        if lot_ratio > app.paper.max_active_lot_too_small_ratio:
            errors.append(f"portfolio_lot_too_small_ratio:{lot_ratio:.6f}")
    else:
        fill_ratio, lot_ratio = None, 0.0
        if session.name.startswith("trade_date="):
            prior_sessions = sorted(
                cand for cand in session.parent.glob("trade_date=*")
                if cand.is_dir() and cand.name < session.name
            )
            if prior_sessions:
                prior_planned = prior_sessions[-1] / "planned_orders.parquet"
                if prior_planned.is_file() and not pd.read_parquet(prior_planned).empty:
                    errors.append("empty_fills_with_prior_planned_orders")
    return {
        "status": "PASS" if not errors else "BLOCK", "errors": errors,
        "portfolio_fill_ratio": fill_ratio,
        "portfolio_lot_too_small_ratio": lot_ratio,
    }


def dated_contract_path(path: Path, trade_date: str, filename: str) -> Path:
    """Resolve either an exact JSON input or a trade-date-partitioned root."""
    path = path.expanduser().resolve()
    if path.suffix.lower() == ".json":
        return path
    return path / f"trade_date={trade_date}" / filename


def write_alert(root: Path, trade_date: str, status: str, errors: list[dict], app: AppConfig) -> None:
    if not app.alerts.enabled:
        return
    path = root / "alerts" / f"daily_{trade_date.replace('-', '')}.json"
    if status in {"BLOCKED", "FAILED", "DEGRADED"}:
        write_json(path, {
            "status": "OPEN", "trade_date": trade_date, "daily_status": status,
            "errors": errors, "updated_at": datetime.now(timezone.utc).isoformat(),
        })
    elif path.is_file() and app.alerts.recover_on_success:
        payload = read_json_dict(path, default={})
        if payload.get("status") == "OPEN":
            payload.update({
                "status": "RECOVERED",
                "recovered_at": datetime.now(timezone.utc).isoformat(),
            })
            write_json(path, payload)


def run_one_day(
    app: AppConfig, trade_date: str, config_sources: dict, *,
    portfolio_release_path: Path, portfolio_approval_path: Path,
) -> Path:
    project = app.paths.project_root
    root = canonical_output_root(project)
    output = root / "daily" / f"trade_date={trade_date}"
    manifest_path = output / "manifest.json"
    release_path = dated_contract_path(
        portfolio_release_path, trade_date, "portfolio_release.json",
    )
    approval_path = dated_contract_path(
        portfolio_approval_path, trade_date, "portfolio_approval.json",
    )
    release_sha256 = sha256_file(release_path) if release_path.is_file() else None
    approval_sha256 = sha256_file(approval_path) if approval_path.is_file() else None
    if manifest_path.is_file():
        existing = read_json_dict(manifest_path, default={})
        raw_existing_portfolio = existing.get("portfolio")
        existing_portfolio = raw_existing_portfolio if isinstance(raw_existing_portfolio, dict) else {}
        if (
            existing.get("status") in {"COMPLETE", "SKIPPED"}
            and existing.get("config_sha256") == app_config_sha256(app)
            and existing_portfolio.get("portfolio_release_sha256") == release_sha256
            and existing_portfolio.get("portfolio_approval_sha256") == approval_sha256
        ):
            cache_valid = True
            if existing.get("status") == "COMPLETE":
                session_dir = root / "paper" / app.daily.portfolio_book / "sessions" / f"trade_date={trade_date}"
                session_manifest_path = session_dir / "manifest.json"
                if session_manifest_path.is_file():
                    session_receipt = read_json_dict(session_manifest_path, default={})
                    if session_receipt.get("status") != "COMPLETE" or session_artifact_issues(
                        session_dir, session_receipt, require_forward_context=False
                    ):
                        cache_valid = False
            if cache_valid:
                return manifest_path
    output.mkdir(parents=True, exist_ok=True)
    stages: list[dict] = []
    errors: list[dict] = []
    status = "COMPLETE"
    portfolio = _runtime(app.daily.portfolio_profile, app)
    active_portfolio = portfolio
    activation = policy(app.daily.activation_policy)

    def _build_payload() -> dict:
        return {
            "schema_version": "daily_run/1.0", "status": status,
            "trade_date": trade_date,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "config_id": "daily", "config_schema_version": app.schema_version,
            "config_sha256": app_config_sha256(app),
            "resolved_config": app_config_payload(app), "config_sources": config_sources,
            "runtime_configs": {app.daily.portfolio_profile: {
                "config_schema_version": portfolio.schema_version,
                "config_sha256": config_sha256(portfolio),
                "resolved_config": config_payload(portfolio),
            }},
            "stages": stages, "errors": errors,
            "portfolio": {
                "profile_id": app.daily.portfolio_profile,
                "book_id": app.daily.portfolio_book,
                "portfolio_release": str(release_path),
                "portfolio_approval": str(approval_path),
                "portfolio_release_sha256": release_sha256,
                "portfolio_approval_sha256": approval_sha256,
                "nav_continuity_across_cutover": False,
            },
        }

    mkt_status = market_status(app.paths.data_root, trade_date)
    if mkt_status == "CLOSED":
        status = "SKIPPED"
    elif mkt_status != "OPEN":
        status = "BLOCKED"
        stages.append({
            "stage": "market_status",
            "status": "BLOCKED",
            "market_status": mkt_status,
            "reason": "trade_calendar_missing_or_unknown",
        })
        errors.append({
            "stage": "market_status",
            "error": f"market_status={mkt_status} for {trade_date} (trade calendar missing or date absent)",
        })
    else:
        try:
            release = load_portfolio_release(release_path, as_of=trade_date)
            approval = load_portfolio_approval(approval_path, release)
            active_portfolio = apply_strategy_budget_release(portfolio, release)
            stages.append({
                "stage": "portfolio_contract", "status": "PASS",
                "portfolio_release_id": release.portfolio_release_id,
                "decision_sha256": release.decision_sha256,
                "policy_sha256": release.policy_sha256,
                "portfolio_release_sha256": release.file_sha256,
                "portfolio_approval_sha256": approval.file_sha256,
            })
        except Exception as exc:
            status = "BLOCKED"
            errors.append({
                "stage": "portfolio_contract", "error": f"{type(exc).__name__}: {exc}",
            })
        if status == "COMPLETE":
            try:
                def _run_refresh_attempt() -> dict[str, object]:
                    attempt_result = run_refresh(
                        date=trade_date,
                        profile_ids=[app.daily.portfolio_profile],
                        app=app,
                    )
                    attempt_dict = (
                        attempt_result if isinstance(attempt_result, dict)
                        else {"status": str(attempt_result)}
                    )
                    if _is_transient_refresh_block(attempt_dict):
                        raise ConnectionError(f"transient data_refresh block for {trade_date}")
                    return attempt_dict

                refreshed = retry(
                    _run_refresh_attempt,
                    app,
                    timeout_seconds=app.retry.refresh_timeout_seconds,
                )
                refreshed_dict = refreshed if isinstance(refreshed, dict) else {"status": str(refreshed)}
                stages.append({"stage": "data_refresh", **refreshed_dict})
                if refreshed_dict.get("status") != "COMPLETE":
                    status = "BLOCKED"
                    errors.append({
                        "stage": "data_refresh",
                        "error": f"data_refresh returned status={refreshed_dict.get('status')}",
                    })
            except Exception as exc:
                status = "BLOCKED"
                errors.append({
                    "stage": "data_refresh", "error": f"{type(exc).__name__}: {exc}",
                })
        regime_dir = root / "regime_checks" / f"trade_date={trade_date}"
        if status == "COMPLETE":
            try:
                run_regime_check(
                    project_root=project, data_root=app.paths.data_root,
                    trade_date=trade_date, config=active_portfolio, policy=activation,
                    policy_id=app.daily.activation_policy, output=regime_dir,
                )
                regime_manifest = read_json_dict(regime_dir / "manifest.json")
                stages.append({
                    "stage": "regime", "status": regime_manifest.get("status"),
                    "output": str(regime_dir),
                })
                if regime_manifest.get("status") == "BLOCK":
                    status = "BLOCKED"
                    errors.append({
                        "stage": "regime",
                        "error": "regime data health status is BLOCK",
                    })
            except Exception as exc:
                status = "BLOCKED"
                errors.append({
                    "stage": "regime", "error": f"{type(exc).__name__}: {exc}",
                })
        if status == "COMPLETE":
            try:
                portfolio_book, _ = ensure_python_book(
                    project_root=project, app=app, runtime=portfolio,
                    profile_id=app.daily.portfolio_profile,
                    book_id=app.daily.portfolio_book, trade_date=trade_date,
                    activation_policy=activation, cutover=True,
                    portfolio_release_path=release_path,
                    portfolio_approval_path=approval_path,
                )
                portfolio_session = run_due_session(
                    project_root=project, app=app, runtime=portfolio,
                    profile_id=app.daily.portfolio_profile,
                    book_id=app.daily.portfolio_book, trade_date=trade_date,
                    activation_policy=activation, regime_check_dir=regime_dir,
                    portfolio_release_path=release_path,
                    portfolio_approval_path=approval_path,
                )
                check = portfolio_session_check(portfolio_session, app)
                stages.append({
                    "stage": "portfolio_paper", "status": check["status"],
                    "book": str(portfolio_book), "session": str(portfolio_session),
                    "check": check,
                })
                if check["status"] != "PASS":
                    status = "BLOCKED"
                    raw_check_errors = check.get("errors")
                    check_errors = raw_check_errors if isinstance(raw_check_errors, (list, tuple)) else []
                    errors.append({
                        "stage": "portfolio_paper",
                        "error": "portfolio_session_check failed: " + ";".join(str(item) for item in check_errors),
                    })
            except Exception as exc:
                status = "BLOCKED"
                errors.append({
                    "stage": "portfolio_paper", "error": f"{type(exc).__name__}: {exc}",
                })
        if status == "COMPLETE" and app.daily.generate_review:
            write_json(output / "resolved_config.json", app_config_payload(app))
            write_json(output / "config_sources.json", config_sources)
            pending_payload = _build_payload()
            pending_payload["status"] = "REVIEW_PENDING"
            write_json(manifest_path, pending_payload)
            try:
                review = build_daily_review(
                    project, app, book_id=app.daily.portfolio_book, trade_date=trade_date,
                )
                stages.append({"stage": "review", "status": "PASS", "output": str(review)})
            except Exception as exc:
                status = "DEGRADED"
                errors.append({
                    "stage": "review", "error": f"{type(exc).__name__}: {exc}",
                })

    write_json(output / "resolved_config.json", app_config_payload(app))
    write_json(output / "config_sources.json", config_sources)
    write_json(manifest_path, _build_payload())
    write_alert(root, trade_date, status, errors, app)
    return manifest_path


def run_daily(
    app: AppConfig, trade_date: str, config_sources: dict, *,
    portfolio_release_path: Path, portfolio_approval_path: Path,
) -> Path:
    root = canonical_output_root(app.paths.project_root)
    with daily_lock(root / "daily" / ".daily.lock"):
        dates = [trade_date]
        if app.daily.catch_up:
            completed: list[str] = []
            for path in sorted((root / "daily").glob("trade_date=*/manifest.json")):
                payload = read_json_dict(path, default={})
                if payload.get("status") in {"COMPLETE", "SKIPPED"}:
                    completed.append(str(payload.get("trade_date", ""))[:10])
            calendar = resolve_trade_calendar_path(app.paths.data_root) or (app.paths.data_root / "tushare" / "trade_cal" / "all.parquet")
            if completed and calendar.exists():
                frame = _read_trade_calendar_frame(calendar)
                values = pd.to_datetime(
                    frame.loc[
                        pd.to_numeric(frame["is_open"], errors="coerce").eq(1),
                        "trade_date",
                    ], errors="coerce",
                ).dropna()
                previous = max(completed)
                dates = sorted({
                    item.date().isoformat() for item in values
                    if previous < item.date().isoformat() <= trade_date
                }) or [trade_date]
        result = None
        for date_value in dates:
            result = run_one_day(
                app, date_value, config_sources,
                portfolio_release_path=portfolio_release_path,
                portfolio_approval_path=portfolio_approval_path,
            )
            if daily_exit_code(result) in {1, 2}:
                break
        if result is None:
            raise RuntimeError("run_daily executed zero dates")
        return result


def daily_exit_code(manifest: Path) -> int:
    status = read_json_dict(manifest, default={}).get("status", "FAILED")
    return EXIT_CODES.get(str(status), 1)


__all__ = [
    "EXIT_CODES", "STATUSES", "daily_exit_code", "daily_lock", "dated_contract_path",
    "market_status", "portfolio_session_check", "retry", "run_daily", "run_one_day",
]
