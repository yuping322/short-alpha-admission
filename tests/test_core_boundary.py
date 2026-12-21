"""Core boundary & ETF slimming regression guards."""

from __future__ import annotations

from pathlib import Path

import pytest


def test_core_zero_reverse_dependency_guard() -> None:
    """Core runtime under src/short_alpha_admission must never import extensions."""
    src_root = Path(__file__).resolve().parents[1] / "src" / "short_alpha_admission"
    offenders = [
        str(p)
        for p in sorted(src_root.rglob("*.py"))
        if "short_alpha_admission_extensions" in p.read_text(encoding="utf-8", errors="ignore")
    ]
    assert offenders == [], f"Reverse import violation in src/: {offenders}"


def test_research_cross_asset_query_has_fields_defined() -> None:
    """Inlined Tushare query in scripts/research_cross_asset_candidates.py must define TUSHARE_FIELDS."""
    from scripts import research_cross_asset_candidates as mod

    assert {"trade_cal", "fund_daily", "fund_adj", "fund_nav", "index_daily"} <= set(
        mod.TUSHARE_FIELDS
    )
    with pytest.raises(KeyError, match="Unsupported Tushare api"):
        mod.query("dummy", "unknown_api")
