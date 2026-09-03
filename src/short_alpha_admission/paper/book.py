from __future__ import annotations

"""Immutable book metadata for rehearsal and true forward paper sessions."""

import csv
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from short_alpha_admission.artifacts.store import computation_source_hash, source_tree_hash, write_json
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
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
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
    book_root = book.expanduser().resolve()
    orders_path = (
        book_root
        / str(payload.get("cancelled_orders_path", "cancelled_at_cutover.csv"))
    ).resolve()
    state_path = book_root / "state.json"
    reasons = []
    if payload.get("status") != "CLOSED_AT_CUTOVER":
        reasons.append("invalid_status")
    try:
        orders_path.relative_to(book_root)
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
    cutover_trade_date = str(cutover_trade_date)[:10]
    if not successor_book:
        raise ValueError("successor_book is required")
    try:
        datetime.strptime(cutover_trade_date, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("cutover_trade_date must be YYYY-MM-DD") from exc
    book = book.expanduser().resolve()
    config_path = book_metadata_path(book)
    state_path = book / "state.json"
    if not config_path.is_file():
        raise FileNotFoundError(f"paper book config is missing: {book}")
    source_state_present = state_path.is_file()
    state = json.loads(state_path.read_text(encoding="utf-8")) if source_state_present else {}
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
    temporary = orders_path.with_suffix(orders_path.suffix + ".writing")
    with temporary.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    os.replace(temporary, orders_path)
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
    profile_path: Path,
    strategy_ids: list[str],
    book_kind: str,
    first_eligible_trade_date: str | None = None,
    history_start: str | None = None,
    execution_contract: dict | None = None,
    activation_policy_path: Path | None = None,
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
    profile_path = profile_path.resolve()
    if not profile_path.exists():
        raise FileNotFoundError(profile_path)
    activation_policy_path = activation_policy_path.resolve() if activation_policy_path else None
    if activation_policy_path and not activation_policy_path.exists():
        raise FileNotFoundError(activation_policy_path)
    book.mkdir(parents=True, exist_ok=True)
    path = book_metadata_path(book)
    payload = {
        "schema_version": "paper_book_config/1.4",
        "book_kind": kind,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "profile_path": str(profile_path),
        "profile_sha256": sha256_file(profile_path),
        "runtime_source_sha256": source_tree_hash(project_root / "src"),
        "computation_source_sha256": computation_source_hash(project_root / "src"),
        "strategies": sorted(strategy_ids),
        "strategy_card_sha256": strategy_card_hashes(project_root, strategy_ids),
        "strategy_plugin_source_sha256": strategy_plugin_hashes(project_root, strategy_ids),
        "first_eligible_trade_date": first_eligible_trade_date,
        "history_start": str(history_start)[:10] if history_start else None,
        "execution_contract": execution_contract,
        "activation_policy_path": str(activation_policy_path) if activation_policy_path else None,
        "activation_policy_sha256": sha256_file(activation_policy_path) if activation_policy_path else None,
    }
    if path.exists():
        existing = json.loads(path.read_text(encoding="utf-8"))
        comparable = ("book_kind", "profile_sha256", "computation_source_sha256", "strategies", "strategy_card_sha256", "strategy_plugin_source_sha256", "first_eligible_trade_date", "history_start", "execution_contract",
                      "activation_policy_sha256")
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
    profile_path: Path,
    strategy_ids: list[str],
    require_forward: bool,
    activation_policy_path: Path | None = None,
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
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("profile_sha256") != sha256_file(profile_path.resolve()):
        raise RuntimeError("paper profile changed after book freeze; start a new book")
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
    if require_forward and activation_policy_path:
        if payload.get("activation_policy_sha256") != sha256_file(activation_policy_path.resolve()):
            raise RuntimeError("activation policy changed after book freeze; start a new book")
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
    release_root: Path, trade_date: str, profile_sha256: str,
) -> tuple[str | None, dict | None]:
    """Load one immutable release receipt scoped by date and frozen profile."""
    date_root = release_root / f"trade_date={trade_date}"
    path = date_root / f"profile={profile_sha256}" / "manifest.json"
    if not path.exists():
        return None, None
    payload = json.loads(path.read_text(encoding="utf-8"))
    return sha256_file(path), payload
