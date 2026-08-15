from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from ops.pending_namechange import ensure_pending_namechange, pending_codes


class FakePro:
    def __init__(self, frame: pd.DataFrame | None):
        self.frame = frame
        self.calls: list[str] = []

    def namechange(self, *, ts_code: str, fields: str) -> pd.DataFrame | None:
        self.calls.append(ts_code)
        return None if self.frame is None else self.frame.copy()


def _state(books_root: Path, prefix: str, code: str) -> None:
    book = books_root / f"{prefix}_alpha"
    book.mkdir(parents=True)
    (book / "state.json").write_text(json.dumps({
        "pending_t_plus_1": [
            {"stock_code": code, "planned_entry_date": "2026-07-30"},
            {"stock_code": "sh.600000", "planned_entry_date": "2026-07-31"},
        ],
    }), encoding="utf-8")


def test_pending_codes_only_includes_orders_due_through_target(tmp_path: Path) -> None:
    _state(tmp_path, "candidate", "sz.002212")

    assert pending_codes(tmp_path, "candidate", "2026-07-30") == ["sz.002212"]


def test_pending_codes_ignores_non_a_shares_rejected_before_settlement(tmp_path: Path) -> None:
    books_root = tmp_path / "books"
    book = books_root / "candidate_alpha"
    book.mkdir(parents=True)
    (book / "state.json").write_text(json.dumps({
        "pending_t_plus_1": [
            {"stock_code": "sh.900916", "planned_entry_date": "2026-07-31"},
            {"stock_code": "sz.200016", "planned_entry_date": "2026-07-31"},
            {"stock_code": "sz.113707", "planned_entry_date": "2026-07-31"},
            {"stock_code": "sh.510300", "planned_entry_date": "2026-07-31"},
            {"stock_code": "sz.159915", "planned_entry_date": "2026-07-31"},
            {"stock_code": "sz.002212", "planned_entry_date": "2026-07-31"},
        ],
    }), encoding="utf-8")

    assert pending_codes(books_root, "candidate", "2026-07-31") == ["sz.002212"]


def test_ensure_pending_namechange_publishes_valid_history_atomically(tmp_path: Path) -> None:
    books_root = tmp_path / "books"
    data_root = tmp_path / "data"
    _state(books_root, "candidate", "sz.002212")
    pro = FakePro(pd.DataFrame({
        "ts_code": ["002212.SZ"],
        "name": ["天融信"],
        "start_date": ["20201126"],
        "end_date": [None],
        "ann_date": ["20201010"],
        "change_reason": ["更名"],
    }))

    result = ensure_pending_namechange(
        books_root=books_root,
        book_prefix="candidate",
        data_root=data_root,
        trade_date="2026-07-30",
        pro=pro,
    )

    output = data_root / "tushare" / "namechange" / "sz_002212.parquet"
    assert result["status"] == "PASS"
    assert result["refreshed_codes"] == ["sz.002212"]
    assert pro.calls == ["002212.SZ"]
    assert output.is_file()
    assert not list(output.parent.glob("*.writing"))


def test_ensure_pending_namechange_fails_closed_on_empty_api_result(tmp_path: Path) -> None:
    books_root = tmp_path / "books"
    _state(books_root, "candidate", "sz.002212")

    with pytest.raises(RuntimeError, match="no namechange history"):
        ensure_pending_namechange(
            books_root=books_root,
            book_prefix="candidate",
            data_root=tmp_path / "data",
            trade_date="2026-07-30",
            pro=FakePro(None),
        )
