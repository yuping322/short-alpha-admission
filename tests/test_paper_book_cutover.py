from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from short_alpha_admission.paper.book import (
    close_book_at_cutover,
    read_book_closure,
    require_book,
)
from short_alpha_admission.infrastructure.files import sha256_file


def _book(root: Path) -> Path:
    root.mkdir()
    (root / "book_config.json").write_text(json.dumps({"book_kind": "FORWARD"}), encoding="utf-8")
    (root / "state.json").write_text(json.dumps({
        "last_trade_date": "2026-07-24",
        "pending_t_plus_1": [{
            "strategy_id": "alpha", "stock_code": "000001",
            "planned_entry_date": "2026-07-27", "tranche_id": "t1",
        }],
    }), encoding="utf-8")
    return root


def test_cutover_closes_pending_orders_without_mutating_state(tmp_path: Path) -> None:
    book = _book(tmp_path / "old")
    before = (book / "state.json").read_bytes()

    receipt = close_book_at_cutover(
        book, successor_book="new", cutover_trade_date="2026-07-27",
    )

    assert receipt["status"] == "CLOSED_AT_CUTOVER"
    assert receipt["verification_status"] == "PASS"
    assert receipt["pending_order_count"] == 1
    assert (book / "state.json").read_bytes() == before
    cancelled = pd.read_csv(book / "cancelled_at_cutover.csv")
    assert cancelled.disposition.tolist() == ["CANCELLED_AT_CUTOVER"]
    assert cancelled.successor_book.tolist() == ["new"]


def test_closed_book_cannot_resume_and_receipt_is_idempotent(tmp_path: Path) -> None:
    book = _book(tmp_path / "old")
    first = close_book_at_cutover(book, successor_book="new", cutover_trade_date="2026-07-27")
    second = close_book_at_cutover(book, successor_book="new", cutover_trade_date="2026-07-27")
    assert first["closed_at"] == second["closed_at"]

    with pytest.raises(RuntimeError, match="closed at cutover"):
        require_book(
            book,
            project_root=tmp_path,
            profile_path=tmp_path / "missing.yaml",
            strategy_ids=[],
            require_forward=True,
        )


def test_unstarted_book_can_be_closed_without_fabricating_state(tmp_path: Path) -> None:
    book = tmp_path / "old"
    book.mkdir()
    (book / "book_config.json").write_text(
        json.dumps({"book_kind": "FORWARD"}), encoding="utf-8"
    )

    first = close_book_at_cutover(book, successor_book="new", cutover_trade_date="2026-07-29")
    second = close_book_at_cutover(book, successor_book="new", cutover_trade_date="2026-07-29")

    assert first["verification_status"] == "PASS"
    assert first["source_state_present"] is False
    assert first["source_state_sha256"] is None
    assert first["pending_order_count"] == 0
    assert second["closed_at"] == first["closed_at"]
    assert not (book / "state.json").exists()


def test_cutover_receipt_detects_state_tampering(tmp_path: Path) -> None:
    book = _book(tmp_path / "old")
    close_book_at_cutover(book, successor_book="new", cutover_trade_date="2026-07-27")
    (book / "state.json").write_text("{}", encoding="utf-8")
    assert read_book_closure(book)["status"] == "INVALID_CLOSURE"


def test_cutover_receipt_rejects_cancelled_orders_outside_book(tmp_path: Path) -> None:
    book = tmp_path / "book"
    book.mkdir()
    outside = tmp_path / "outside.csv"
    outside.write_text("disposition\nCANCELLED_AT_CUTOVER\n", encoding="utf-8")
    (book / "book_closure.json").write_text(json.dumps({
        "status": "CLOSED_AT_CUTOVER",
        "cancelled_orders_path": "../outside.csv",
        "cancelled_orders_sha256": sha256_file(outside),
        "source_state_present": False,
    }), encoding="utf-8")

    receipt = read_book_closure(book)

    assert receipt["status"] == "INVALID_CLOSURE"
    assert "cancelled_orders_path_outside_book" in receipt["reasons"]


def test_cutover_rejects_an_invalid_contract(tmp_path: Path) -> None:
    book = _book(tmp_path / "old")
    with pytest.raises(ValueError, match="successor_book"):
        close_book_at_cutover(book, successor_book="", cutover_trade_date="2026-07-27")
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        close_book_at_cutover(book, successor_book="new", cutover_trade_date="not-a-date")
