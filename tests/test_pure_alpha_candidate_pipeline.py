"""Smoke tests for candidate pipeline helpers."""

from __future__ import annotations

from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_candidate_queue_csv_exists() -> None:
    path = PROJECT_ROOT / "resources" / "candidate_queue" / "candidate_queue.csv"
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    assert "sniper_panic_pcr_breadth_v1" in text
    assert "strategy_lottery_limit20_v1" in text


def test_tier1_event_formula_smoke() -> None:
    import sys

    sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
    from run_pure_alpha_candidate_pipeline import _tier1_event_formula_smoke

    out = _tier1_event_formula_smoke()
    assert out["pass"] is True
    assert out.get("mode") == "synthetic"