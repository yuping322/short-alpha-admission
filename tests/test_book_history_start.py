from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

OPS = Path(__file__).resolve().parents[1] / "ops"
if str(OPS) not in sys.path:
    sys.path.insert(0, str(OPS))

from book_history_start import resolve_history_start


def test_new_book_uses_default_history_start(tmp_path: Path) -> None:
    assert resolve_history_start(tmp_path / "new-book", "2024-05-20") == "2024-05-20"


def test_existing_book_uses_its_frozen_history_start(tmp_path: Path) -> None:
    book = tmp_path / "book"
    book.mkdir()
    (book / "book_config.json").write_text(
        json.dumps({"history_start": "2021-01-01"}), encoding="utf-8"
    )

    assert resolve_history_start(book, "2024-05-21") == "2021-01-01"


def test_existing_forward_book_without_history_start_fails_closed(tmp_path: Path) -> None:
    book = tmp_path / "book"
    book.mkdir()
    (book / "book_config.json").write_text("{}", encoding="utf-8")

    with pytest.raises(RuntimeError, match="does not freeze history_start"):
        resolve_history_start(book, "2024-05-21")
