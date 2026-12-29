from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from short_alpha_admission.config import AppConfig, RunConfig
from short_alpha_admission.config.app import _read_trade_calendar_frame, resolve_trade_calendar_path
from short_alpha_admission.infrastructure.paths import canonical_output_root
from short_alpha_admission.paper.evidence import session_artifact_issues
from short_alpha_admission.paper.book import (
    book_metadata_path,
    close_book_at_cutover,
    init_book,
    read_book_closure,
    require_book,
)
from short_alpha_admission.paper.main import run_paper_daily
from short_alpha_admission.contracts.portfolio_release import load_portfolio_approval, load_portfolio_release


LEGACY_FORMAL_BOOK = "forward_paper_daily_v9_standalone_v1"
PYTHON_FORMAL_BOOK = "forward_paper_daily_v9_python_v1"
_LEGACY_RETIRED_BOOKS = (
    "forward_paper_candidates_v3_python_v1",
    LEGACY_FORMAL_BOOK,
    "forward_paper_candidates_v3_standalone_v1",
)


def profile_for_book(app: AppConfig, book_id: str) -> str:
    if book_id == app.daily.portfolio_book or book_id.startswith(app.daily.portfolio_book + "_"):
        return app.daily.portfolio_profile
    raise ValueError(
        f"new paper sessions only support the unified portfolio Book: {app.daily.portfolio_book}"
    )


def predecessor_for_book(app: AppConfig, book_id: str) -> str | None:
    if book_id == app.daily.portfolio_book:
        return PYTHON_FORMAL_BOOK
    return None


def _last_complete_date(book: Path) -> str | None:
    dates: list[str] = []
    for manifest in book.glob("sessions/trade_date=*/manifest.json"):
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        if payload.get("status") == "COMPLETE":
            dates.append(str(payload.get("trade_date") or manifest.parent.name.removeprefix("trade_date="))[:10])
    return max(dates) if dates else None


def _next_open_date(data_root: Path, after: str, fallback: str) -> str:
    path = resolve_trade_calendar_path(data_root)
    if path is not None and path.exists():
        frame = _read_trade_calendar_frame(path)
        values = pd.to_datetime(
            frame.loc[pd.to_numeric(frame["is_open"], errors="coerce").eq(1), "trade_date"],
            errors="coerce",
        ).dropna()
        later = values[values > pd.Timestamp(after)]
        if not later.empty:
            return later.min().date().isoformat()
    return fallback


def execution_contract(runtime: RunConfig, app: AppConfig) -> dict[str, float]:
    primary = runtime.primary
    return {
        "one_way_cost": primary.one_way_cost,
        "paper_slippage_bps": app.paper.paper_slippage_bps,
        "capital_base_cny": runtime.capital_base_cny,
        "min_amount_cny": primary.min_amount_cny,
        "max_open_gap": primary.max_open_gap,
        "participation_rate": primary.participation_rate,
        "min_active_fill_ratio": app.paper.min_active_fill_ratio,
        "max_active_lot_too_small_ratio": app.paper.max_active_lot_too_small_ratio,
    }


def ensure_python_book(
    *, project_root: Path, app: AppConfig, runtime: RunConfig, profile_id: str,
    book_id: str, trade_date: str, activation_policy: dict,
    cutover: bool,
    portfolio_release_path: Path | None = None,
    portfolio_approval_path: Path | None = None,
) -> tuple[Path, dict]:
    if "/" in book_id or "\\" in book_id or book_id in {"", ".", ".."}:
        raise ValueError("book must be a simple book ID")
    book = canonical_output_root(project_root) / "paper" / book_id
    contract = execution_contract(runtime, app)
    if profile_id == app.daily.portfolio_profile:
        if portfolio_release_path is None or portfolio_approval_path is None:
            raise ValueError("unified FORWARD book requires Portfolio Release and approval")
        release = load_portfolio_release(portfolio_release_path, as_of=trade_date)
        load_portfolio_approval(portfolio_approval_path, release)
    roster = [item.strategy_id for item in runtime.allocations if item.enabled]
    if book_metadata_path(book).is_file():
        existing = require_book(
            book, project_root=project_root, config=runtime,
            strategy_ids=roster, require_forward=True,
            activation_policy=activation_policy,
            portfolio_release_path=portfolio_release_path,
            portfolio_approval_path=portfolio_approval_path,
            as_of=trade_date,
        )
        if str(existing.get("history_start") or "")[:10] != str(runtime.start)[:10]:
            raise RuntimeError("paper history_start changed after book freeze; start a new book")
        if existing.get("execution_contract") != contract:
            raise RuntimeError("paper execution contract changed after book freeze; start a new book")
        return book, existing
    predecessor_id = predecessor_for_book(app, book_id) if cutover else None
    predecessor = book.parent / predecessor_id if predecessor_id else None
    if predecessor is not None and not (predecessor / "book_config.json").is_file():
        predecessor = None
    previous_date = _last_complete_date(predecessor) if predecessor is not None else None
    eligible = _next_open_date(app.paths.data_root, previous_date, trade_date) if previous_date else trade_date
    payload = init_book(
        book, project_root=project_root, config=runtime, config_id=profile_id,
        strategy_ids=roster, book_kind="FORWARD",
        first_eligible_trade_date=eligible, history_start=runtime.start,
        execution_contract=contract, activation_policy=activation_policy,
        activation_policy_id=app.daily.activation_policy,
        portfolio_release_path=portfolio_release_path,
        portfolio_approval_path=portfolio_approval_path,
        as_of=trade_date,
        supersedes_book=predecessor,
    )
    if cutover and book_id == app.daily.portfolio_book:
        for predecessor_id in _LEGACY_RETIRED_BOOKS:
            other = book.parent / predecessor_id
            if (other / "book_config.json").is_file() and other != predecessor:
                close_book_at_cutover(
                    other, successor_book=book.name, cutover_trade_date=eligible,
                    reason="UNIFIED_PORTFOLIO_CUTOVER",
                )
    return book, payload


def run_due_session(
    *, project_root: Path, app: AppConfig, runtime: RunConfig, profile_id: str,
    book_id: str, trade_date: str, activation_policy: dict,
    portfolio_release_path: Path | None = None,
    portfolio_approval_path: Path | None = None,
    regime_check_dir: Path | None = None,
    account_execution: bool = False,
    book_kind: str = "FORWARD",
    history_start: str | None = None,
) -> Path:
    contract = execution_contract(runtime, app)
    roster = [item.strategy_id for item in runtime.allocations if item.enabled]
    return run_paper_daily(
        root=project_root, project_root=project_root, strategy_ids=roster,
        trade_date=trade_date, history_start=history_start or runtime.start,
        output_root=canonical_output_root(project_root) / "paper",
        run_id=book_id, config=runtime, config_id=profile_id,
        cost=contract["one_way_cost"],
        paper_slippage_bps=contract["paper_slippage_bps"],
        capital_base_cny=contract["capital_base_cny"],
        min_amount_cny=contract["min_amount_cny"],
        max_open_gap=contract["max_open_gap"],
        participation_rate=contract["participation_rate"],
        min_active_fill_ratio=contract.get("min_active_fill_ratio", 0.30),
        max_active_lot_too_small_ratio=contract.get("max_active_lot_too_small_ratio", 0.05),
        book_kind=book_kind, activation_policy=activation_policy,
        account_execution=account_execution,
        regime_check_dir=(
            regime_check_dir
            or canonical_output_root(project_root) / "regime_checks" / f"trade_date={trade_date}"
        ),
        portfolio_release_path=portfolio_release_path,
        portfolio_approval_path=portfolio_approval_path,
    )


def book_status(book: Path) -> dict[str, object]:
    config_path = book / "book_config.json"
    if not config_path.is_file():
        return {"status": "MISSING_BOOK", "book": str(book), "session_count": 0}
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"status": "INVALID_BOOK_CONFIG", "book": str(book), "book_id": book.name, "session_count": 0}
    if not isinstance(payload, dict):
        return {"status": "INVALID_BOOK_CONFIG", "book": str(book), "book_id": book.name, "session_count": 0}
    sessions = sorted(book.glob("sessions/trade_date=*"))
    complete = 0
    corrupted = 0
    latest = None
    for session in sessions:
        manifest = session / "manifest.json"
        try:
            receipt = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            corrupted += 1
            continue
        if not isinstance(receipt, dict):
            corrupted += 1
            continue
        latest = max(str(receipt.get("trade_date", ""))[:10], latest or "")
        if receipt.get("status") == "COMPLETE":
            issues = session_artifact_issues(session, receipt, require_forward_context=False)
            if issues:
                corrupted += 1
            else:
                complete += 1
    closure = read_book_closure(book)
    status = (
        "INVALID_CLOSURE" if closure.get("status") == "INVALID_CLOSURE"
        else "CORRUPTED_SESSIONS" if corrupted > 0
        else "READY_CLOSED" if closure.get("status") == "CLOSED_AT_CUTOVER"
        else "READY" if complete > 0
        else "INCOMPLETE_SESSIONS" if sessions
        else "READY_NO_SESSIONS"
    )
    return {
        "status": status, "book": str(book), "book_id": book.name,
        "schema_version": payload.get("schema_version"),
        "config_id": payload.get("config_id"),
        "config_sha256": payload.get("config_sha256") or payload.get("profile_sha256"),
        "session_count": len(sessions), "complete_session_count": complete,
        "corrupted_session_count": corrupted,
        "last_trade_date": latest, "cutover": closure,
    }


__all__ = [
    "book_status", "ensure_python_book", "execution_contract", "predecessor_for_book",
    "profile_for_book", "PYTHON_FORMAL_BOOK", "run_due_session",
]
