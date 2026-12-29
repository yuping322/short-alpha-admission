from __future__ import annotations

"""Immutable book metadata for rehearsal and true forward paper sessions."""

import csv
import hashlib
import json
import os
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

from short_alpha_admission.artifacts.store import computation_source_hash, source_tree_hash, write_json
from short_alpha_admission.config import RunConfig, config_payload, config_sha256
from short_alpha_admission.infrastructure.files import sha256_file
from short_alpha_admission.plugins.registry import resolve_registry


def book_metadata_path(book: Path) -> Path:
    return book / "book_config.json"


def strategy_card_hashes(project_root: Path, strategy_ids: list[str]) -> dict[str, str]:
    """Return the immutable card contract for a frozen strategy roster."""
    specs = resolve_registry(project_root, strategy_ids)
    return {spec.strategy_id: sha256_file(spec.card_path) for spec in specs}


def strategy_plugin_hashes(project_root: Path, strategy_ids: list[str]) -> dict[str, str]:
    """Return the computation-plugin source contract for a frozen roster."""
    specs = resolve_registry(project_root, strategy_ids)
    hashes = {spec.strategy_id: str(spec.plugin_source_hash) for spec in specs}
    missing = sorted(strategy_id for strategy_id, digest in hashes.items() if not digest)
    if missing:
        raise RuntimeError(
            "strategy plugins do not expose a source hash: " + ", ".join(missing)
        )
    return hashes


def _canonical_sha256(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()


def read_book_closure(book: Path) -> dict:
    """Read and verify an append-only book cutover receipt."""
    path = book / "book_closure.json"
    if not path.is_file():
        return {"status": "OPEN", "pending_order_count": None}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"status": "INVALID_CLOSURE", "reason": "invalid_json"}
    if not isinstance(payload, dict):
        return {"status": "INVALID_CLOSURE", "reason": "invalid_json"}
    book_root = book.expanduser().resolve()
    raw_orders_path = (
        book_root
        / str(payload.get("cancelled_orders_path", "cancelled_at_cutover.csv"))
    ).resolve()
    orders_path: Path | None = raw_orders_path
    state_path = book_root / "state.json"
    reasons = []
    if payload.get("status") != "CLOSED_AT_CUTOVER":
        reasons.append("invalid_status")
    try:
        raw_orders_path.relative_to(book_root)
    except ValueError:
        reasons.append("cancelled_orders_path_outside_book")
        orders_path = None
    if (
        orders_path is not None
        and (
            not orders_path.is_file()
            or sha256_file(orders_path) != payload.get("cancelled_orders_sha256")
        )
    ):
        reasons.append("cancelled_orders_hash_mismatch")
    source_state_present = bool(payload.get("source_state_present", True))
    if source_state_present:
        if not state_path.is_file() or sha256_file(state_path) != payload.get("source_state_sha256"):
            reasons.append("source_state_hash_mismatch")
    elif state_path.exists():
        reasons.append("unexpected_state_after_unstarted_closure")
    return payload | ({"verification_status": "PASS"} if not reasons else {
        "status": "INVALID_CLOSURE", "verification_status": "FAIL", "reasons": reasons,
    })


def close_book_at_cutover(
    book: Path,
    *,
    successor_book: str,
    cutover_trade_date: str,
    reason: str = "RUNTIME_VERSION_CUTOVER",
) -> dict:
    """Close a frozen book without mutating its sessions or historical state."""
    successor_book = str(successor_book).strip()
    cutover_trade_date = str(cutover_trade_date).strip()
    if not successor_book:
        raise ValueError("successor_book is required")
    try:
        if len(cutover_trade_date) != 10 or date.fromisoformat(cutover_trade_date).isoformat() != cutover_trade_date:
            raise ValueError("cutover_trade_date must be YYYY-MM-DD")
    except ValueError as exc:
        raise ValueError("cutover_trade_date must be YYYY-MM-DD") from exc
    book = book.expanduser().resolve()
    config_path = book_metadata_path(book)
    state_path = book / "state.json"
    if not config_path.is_file():
        raise FileNotFoundError(f"paper book config is missing: {book}")
    source_state_present = state_path.is_file()
    state = json.loads(state_path.read_text(encoding="utf-8")) if source_state_present else {}
    if not isinstance(state, dict):
        raise ValueError(f"paper book state.json must be a JSON object: {book}")
    source_state_sha256 = sha256_file(state_path) if source_state_present else None
    pending_value = state.get("pending_t_plus_1") or []
    if not isinstance(pending_value, list) or not all(isinstance(item, dict) for item in pending_value):
        raise ValueError(f"paper book pending_t_plus_1 must be a list of records: {book}")
    pending = list(pending_value)
    existing = read_book_closure(book)
    if existing.get("status") == "CLOSED_AT_CUTOVER":
        expected = (successor_book, cutover_trade_date, len(pending), source_state_sha256)
        actual = (
            str(existing.get("successor_book")), str(existing.get("cutover_trade_date"))[:10],
            int(existing.get("pending_order_count", -1)), existing.get("source_state_sha256"),
        )
        if actual != expected:
            raise FileExistsError(f"paper book is already closed with another cutover contract: {book}")
        return existing
    if existing.get("status") == "INVALID_CLOSURE":
        raise RuntimeError(f"paper book has an invalid cutover receipt: {book}")

    rows = []
    for item in pending:
        row = dict(item)
        row.update({
            "disposition": "CANCELLED_AT_CUTOVER",
            "cutover_reason": reason,
            "successor_book": successor_book,
            "cutover_trade_date": cutover_trade_date,
        })
        rows.append(row)
    fields = [
        "strategy_id", "stock_code", "planned_entry_date", "tranche_id",
        "disposition", "cutover_reason", "successor_book", "cutover_trade_date",
    ]
    orders_path = book / "cancelled_at_cutover.csv"
    temporary = orders_path.with_name(f".{orders_path.name}.{os.getpid()}.{uuid.uuid4().hex[:12]}.writing")
    try:
        with temporary.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, orders_path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    payload = {
        "schema_version": "paper_book_closure/1.0",
        "status": "CLOSED_AT_CUTOVER",
        "book": book.name,
        "successor_book": successor_book,
        "cutover_trade_date": cutover_trade_date,
        "reason": reason,
        "closed_at": datetime.now(timezone.utc).isoformat(),
        "last_trade_date": state.get("last_trade_date"),
        "pending_order_count": len(pending),
        "pending_orders_sha256": _canonical_sha256(pending),
        "cancelled_order_count": len(rows),
        "cancelled_orders_path": orders_path.name,
        "cancelled_orders_sha256": sha256_file(orders_path),
        "source_state_present": source_state_present,
        "source_state_sha256": source_state_sha256,
    }
    write_json(book / "book_closure.json", payload)
    return read_book_closure(book)


def init_book(
    book: Path,
    *,
    project_root: Path,
    profile_path: Path | None = None,
    config: RunConfig | None = None,
    config_id: str | None = None,
    strategy_ids: list[str],
    book_kind: str,
    first_eligible_trade_date: str | None = None,
    history_start: str | None = None,
    execution_contract: dict | None = None,
    activation_policy_path: Path | None = None,
    activation_policy: dict | None = None,
    activation_policy_id: str | None = None,
    portfolio_release_path: Path | None = None,
    portfolio_approval_path: Path | None = None,
    as_of: str | None = None,
    supersedes_book: Path | None = None,
) -> dict:
    kind = book_kind.upper()
    if kind not in {"REHEARSAL", "FORWARD"}:
        raise ValueError("book_kind must be REHEARSAL or FORWARD")
    if kind == "FORWARD" and not history_start:
        raise ValueError("FORWARD book requires a fixed history_start")
    if kind == "FORWARD" and not execution_contract:
        raise ValueError("FORWARD book requires a frozen execution_contract")
    if supersedes_book is not None and not first_eligible_trade_date:
        raise ValueError("first_eligible_trade_date is required when superseding a paper book")
    previous = supersedes_book.expanduser().resolve() if supersedes_book is not None else None
    if previous == book.expanduser().resolve():
        raise ValueError("a paper book cannot supersede itself")
    if previous is not None and not book_metadata_path(previous).is_file():
        raise FileNotFoundError(f"predecessor paper book config is missing: {previous}")
    if (profile_path is None) == (config is None):
        raise ValueError("provide exactly one of profile_path or config")
    profile_path = profile_path.resolve() if profile_path is not None else None
    if profile_path is not None and not profile_path.exists():
        raise FileNotFoundError(profile_path)
    if activation_policy_path is not None and activation_policy is not None:
        raise ValueError("activation policy must come from a path or Python config, not both")
    activation_policy_path = activation_policy_path.resolve() if activation_policy_path else None
    if activation_policy_path and not activation_policy_path.exists():
        raise FileNotFoundError(activation_policy_path)
    portfolio_release_path = portfolio_release_path.resolve() if portfolio_release_path else None
    if portfolio_release_path and not portfolio_release_path.exists():
        raise FileNotFoundError(portfolio_release_path)
    portfolio_contract = None
    if portfolio_release_path:
        from short_alpha_admission.contracts.portfolio_release import (
            load_portfolio_approval,
            load_portfolio_release,
        )
        release = load_portfolio_release(portfolio_release_path, as_of=as_of or first_eligible_trade_date)
        if portfolio_approval_path is not None:
            load_portfolio_approval(portfolio_approval_path, release)
        elif kind == "FORWARD":
            raise RuntimeError("FORWARD Portfolio Release requires a human approval receipt")
        portfolio_contract = {
            "decision_level": release.decision_level,
            "policy_sha256": release.policy_sha256,
            "initial_portfolio_release_id": release.portfolio_release_id,
        }
    book.mkdir(parents=True, exist_ok=True)
    path = book_metadata_path(book)
    python_config = config is not None
    if config is not None:
        runtime_sha = config_sha256(config)
    else:
        if profile_path is None:
            raise ValueError("either config or profile_path must be provided")
        runtime_sha = sha256_file(profile_path)
    runtime_payload = config_payload(config) if config is not None else None
    policy_sha = (
        _canonical_sha256(activation_policy) if activation_policy is not None
        else sha256_file(activation_policy_path) if activation_policy_path else None
    )
    payload = {
        "schema_version": "paper_book_config/2.0" if python_config else "paper_book_config/1.5",
        "book_kind": kind,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "config_id": config_id if python_config else None,
        "config_schema_version": "runtime_config/2.0" if python_config else None,
        "config_sha256": runtime_sha,
        "resolved_config": runtime_payload,
        "profile_path": str(profile_path) if profile_path is not None else None,
        "profile_sha256": runtime_sha if profile_path is not None else None,
        "runtime_source_sha256": source_tree_hash(project_root / "src"),
        "computation_source_sha256": computation_source_hash(project_root / "src"),
        "strategies": sorted(strategy_ids),
        "strategy_card_sha256": strategy_card_hashes(project_root, strategy_ids),
        "strategy_plugin_source_sha256": strategy_plugin_hashes(project_root, strategy_ids),
        "first_eligible_trade_date": first_eligible_trade_date,
        "history_start": str(history_start)[:10] if history_start else None,
        "execution_contract": execution_contract,
        "activation_policy_path": str(activation_policy_path) if activation_policy_path else None,
        "activation_policy_id": activation_policy_id if activation_policy is not None else None,
        "activation_policy": activation_policy,
        "activation_policy_sha256": policy_sha,
        "portfolio_release_contract": portfolio_contract,
    }
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"paper book config is invalid: {path}") from exc
        if not isinstance(existing, dict):
            raise RuntimeError(f"paper book config is invalid: {path}")
        comparable = ("book_kind", "config_sha256", "profile_sha256", "computation_source_sha256", "strategies", "strategy_card_sha256", "strategy_plugin_source_sha256", "first_eligible_trade_date", "history_start", "execution_contract",
                      "activation_policy_sha256", "portfolio_release_contract")
        if any(existing.get(key) != payload.get(key) for key in comparable):
            raise FileExistsError(f"paper book is already frozen with another contract: {book}")
        result = existing
    else:
        write_json(path, payload)
        result = payload
    if previous is not None:
        close_book_at_cutover(
            previous,
            successor_book=book.name,
            cutover_trade_date=str(first_eligible_trade_date)[:10],
        )
    return result


def require_book(
    book: Path,
    *,
    project_root: Path,
    profile_path: Path | None = None,
    config: RunConfig | None = None,
    strategy_ids: list[str],
    require_forward: bool,
    activation_policy_path: Path | None = None,
    activation_policy: dict | None = None,
    portfolio_release_path: Path | None = None,
    portfolio_approval_path: Path | None = None,
    as_of: str | None = None,
) -> dict:
    closure = read_book_closure(book)
    if closure.get("status") == "CLOSED_AT_CUTOVER":
        raise RuntimeError(
            f"paper book is closed at cutover to {closure.get('successor_book')}; start or use the successor book"
        )
    if closure.get("status") == "INVALID_CLOSURE":
        raise RuntimeError("paper book has an invalid cutover receipt")
    path = book_metadata_path(book)
    if not path.exists():
        if require_forward:
            raise RuntimeError("forward paper requires a frozen book; run paper-init before market close")
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"paper book config is invalid: {path}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError(f"paper book config is invalid: {path}")
    if (profile_path is None) == (config is None):
        raise ValueError("provide exactly one of profile_path or config")
    actual_runtime_sha = (
        config_sha256(config) if config is not None else (sha256_file(profile_path.resolve()) if profile_path is not None else '')
    )
    expected_runtime_sha = payload.get("config_sha256") or payload.get("profile_sha256")
    if expected_runtime_sha != actual_runtime_sha:
        subject = "profile" if profile_path is not None else "runtime config"
        raise RuntimeError(f"paper {subject} changed after book freeze; start a new book")
    if sorted(payload.get("strategies", [])) != sorted(strategy_ids):
        raise RuntimeError("paper strategy roster changed after book freeze; start a new book")
    expected_cards = payload.get("strategy_card_sha256")
    if require_forward and not expected_cards:
        raise RuntimeError("forward paper book does not freeze strategy cards; start a new book")
    if expected_cards and expected_cards != strategy_card_hashes(project_root, strategy_ids):
        raise RuntimeError("strategy card changed after book freeze; start a new book")
    expected_plugins = payload.get("strategy_plugin_source_sha256")
    if require_forward and not expected_plugins:
        raise RuntimeError("forward paper book does not freeze strategy plugin source; start a new book")
    if expected_plugins and expected_plugins != strategy_plugin_hashes(project_root, strategy_ids):
        raise RuntimeError("strategy plugin source changed after book freeze; start a new book")
    if require_forward and (activation_policy_path or activation_policy is not None):
        actual_policy_sha = (
            _canonical_sha256(activation_policy) if activation_policy is not None
            else (sha256_file(activation_policy_path.resolve()) if activation_policy_path is not None else '')
        )
        if payload.get("activation_policy_sha256") != actual_policy_sha:
            raise RuntimeError("activation policy changed after book freeze; start a new book")
    expected_portfolio = payload.get("portfolio_release_contract")
    if portfolio_release_path:
        from short_alpha_admission.contracts.portfolio_release import (
            load_portfolio_approval,
            load_portfolio_release,
        )
        release = load_portfolio_release(portfolio_release_path, as_of=as_of)
        if portfolio_approval_path is not None:
            load_portfolio_approval(portfolio_approval_path, release)
        elif require_forward:
            raise RuntimeError("FORWARD Portfolio Release requires a human approval receipt")
        actual_portfolio = {
            "decision_level": release.decision_level,
            "policy_sha256": release.policy_sha256,
        }
        expected_core = {
            "decision_level": (expected_portfolio or {}).get("decision_level"),
            "policy_sha256": (expected_portfolio or {}).get("policy_sha256"),
        }
        if expected_core != actual_portfolio:
            raise RuntimeError("Portfolio Release policy changed after book freeze; start a new book")
    elif require_forward and expected_portfolio:
        raise RuntimeError("forward book requires a current Portfolio Release")
    if require_forward and payload.get("book_kind") != "FORWARD":
        raise RuntimeError("forward session requires a FORWARD book")
    expected_computation = payload.get("computation_source_sha256")
    if require_forward and not expected_computation:
        raise RuntimeError("forward paper book does not freeze computation contract; start a new book")
    if require_forward and expected_computation != computation_source_hash(project_root / "src"):
        raise RuntimeError("paper computation changed after book freeze; start a new book")
    if require_forward and not isinstance(payload.get("execution_contract"), dict):
        raise RuntimeError("forward paper book does not freeze execution contract; start a new book")
    return payload


def release_manifest(
    release_root: Path, trade_date: str, identity_sha256: str,
) -> tuple[str | None, dict | None]:
    """Load one immutable release receipt scoped by date and frozen profile."""
    date_root = release_root / f"trade_date={trade_date}"
    path = date_root / f"config={identity_sha256}" / "manifest.json"
    if not path.exists():
        path = date_root / f"profile={identity_sha256}" / "manifest.json"
        if not path.exists():
            return None, None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, None
    if not isinstance(payload, dict):
        return None, None
    return sha256_file(path), payload
