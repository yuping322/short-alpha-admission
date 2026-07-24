from __future__ import annotations

"""Immutable book metadata for rehearsal and true forward paper sessions."""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from .artifacts import source_tree_hash, write_json
from .registry import resolve_registry


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def book_metadata_path(book: Path) -> Path:
    return book / "book_config.json"


def strategy_card_hashes(project_root: Path, strategy_ids: list[str]) -> dict[str, str]:
    """Return the immutable card contract for a frozen strategy roster."""
    specs = resolve_registry(project_root, strategy_ids)
    return {spec.strategy_id: file_sha256(spec.card_path) for spec in specs}


def init_book(
    book: Path,
    *,
    project_root: Path,
    profile_path: Path,
    strategy_ids: list[str],
    book_kind: str,
    first_eligible_trade_date: str | None = None,
    activation_policy_path: Path | None = None,
) -> dict:
    kind = book_kind.upper()
    if kind not in {"REHEARSAL", "FORWARD"}:
        raise ValueError("book_kind must be REHEARSAL or FORWARD")
    profile_path = profile_path.resolve()
    if not profile_path.exists():
        raise FileNotFoundError(profile_path)
    activation_policy_path = activation_policy_path.resolve() if activation_policy_path else None
    if activation_policy_path and not activation_policy_path.exists():
        raise FileNotFoundError(activation_policy_path)
    book.mkdir(parents=True, exist_ok=True)
    path = book_metadata_path(book)
    payload = {
        "schema_version": "paper_book_config/1.1",
        "book_kind": kind,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "profile_path": str(profile_path),
        "profile_sha256": file_sha256(profile_path),
        "runtime_source_sha256": source_tree_hash(project_root / "src"),
        "strategies": sorted(strategy_ids),
        "strategy_card_sha256": strategy_card_hashes(project_root, strategy_ids),
        "first_eligible_trade_date": first_eligible_trade_date,
        "activation_policy_path": str(activation_policy_path) if activation_policy_path else None,
        "activation_policy_sha256": file_sha256(activation_policy_path) if activation_policy_path else None,
    }
    if path.exists():
        existing = json.loads(path.read_text(encoding="utf-8"))
        comparable = ("book_kind", "profile_sha256", "runtime_source_sha256", "strategies", "strategy_card_sha256", "first_eligible_trade_date",
                      "activation_policy_sha256")
        if any(existing.get(key) != payload.get(key) for key in comparable):
            raise FileExistsError(f"paper book is already frozen with another contract: {book}")
        return existing
    write_json(path, payload)
    return payload


def require_book(
    book: Path,
    *,
    project_root: Path,
    profile_path: Path,
    strategy_ids: list[str],
    require_forward: bool,
    activation_policy_path: Path | None = None,
) -> dict:
    path = book_metadata_path(book)
    if not path.exists():
        if require_forward:
            raise RuntimeError("forward paper requires a frozen book; run paper-init before market close")
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("profile_sha256") != file_sha256(profile_path.resolve()):
        raise RuntimeError("paper profile changed after book freeze; start a new book")
    if sorted(payload.get("strategies", [])) != sorted(strategy_ids):
        raise RuntimeError("paper strategy roster changed after book freeze; start a new book")
    expected_cards = payload.get("strategy_card_sha256")
    if require_forward and not expected_cards:
        raise RuntimeError("forward paper book does not freeze strategy cards; start a new book")
    if expected_cards and expected_cards != strategy_card_hashes(project_root, strategy_ids):
        raise RuntimeError("strategy card changed after book freeze; start a new book")
    if require_forward and activation_policy_path:
        if payload.get("activation_policy_sha256") != file_sha256(activation_policy_path.resolve()):
            raise RuntimeError("activation policy changed after book freeze; start a new book")
    if require_forward and payload.get("book_kind") != "FORWARD":
        raise RuntimeError("forward session requires a FORWARD book")
    if require_forward and payload.get("runtime_source_sha256") != source_tree_hash(project_root / "src"):
        raise RuntimeError("paper runtime changed after book freeze; start a new book")
    return payload


def release_manifest(
    release_root: Path, trade_date: str, profile_sha256: str | None = None,
) -> tuple[str | None, dict | None]:
    """Load one immutable release receipt.

    Current releases are scoped by both trade date and frozen profile.  The
    legacy date-only path remains readable for previously created books.
    """
    date_root = release_root / f"trade_date={trade_date}"
    path = (date_root / f"profile={profile_sha256}" / "manifest.json") if profile_sha256 else (date_root / "manifest.json")
    if profile_sha256 and not path.exists():
        # Backward compatibility for an old date-only receipt.  Its embedded
        # profile hash is still checked by the caller before use.
        path = date_root / "manifest.json"
    if not path.exists():
        return None, None
    payload = json.loads(path.read_text(encoding="utf-8"))
    return file_sha256(path), payload
