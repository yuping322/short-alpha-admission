from __future__ import annotations

from pathlib import Path

import short_alpha_admission.paper as paper
import short_alpha_admission.paper.main as paper_main

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_a10_04b_unguarded_dead_run_paper_session_removed() -> None:
    """A10-04b: Dead unguarded legacy run_paper_session must not be exposed."""
    assert not hasattr(paper_main, "run_paper_session")
    assert not hasattr(paper, "run_paper_session")


def test_a10_04c_empty_legacy_ops_package_removed() -> None:
    """A10-04c: Empty legacy ops/__init__.py remnant must be removed."""
    assert not (PROJECT_ROOT / "ops" / "__init__.py").exists()
