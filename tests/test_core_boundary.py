"""Core boundary & ETF slimming regression guards."""

from __future__ import annotations

from pathlib import Path



def test_core_zero_reverse_dependency_guard() -> None:
    """Core runtime under src/short_alpha_admission must never import extensions."""
    src_root = Path(__file__).resolve().parents[1] / "src" / "short_alpha_admission"
    offenders = [
        str(p)
        for p in sorted(src_root.rglob("*.py"))
        if "short_alpha_admission_extensions" in p.read_text(encoding="utf-8", errors="ignore")
    ]
    assert offenders == [], f"Reverse import violation in src/: {offenders}"


