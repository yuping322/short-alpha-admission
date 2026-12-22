"""December 2026 audit pass-2 regressions (#103–#106)."""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from short_alpha_admission.review.overlap import _cumulative_nav


def test_overlap_cumulative_nav_does_not_fillna_before_cumprod() -> None:
    returns = pd.Series([0.01, float("nan"), -0.02, 0.0])
    nav = _cumulative_nav(returns)
    qc_style = (1.0 + returns.fillna(0.0)).cumprod()
    assert nav.iloc[0] == pytest.approx(1.01)
    assert pd.isna(nav.iloc[1])
    assert qc_style.iloc[1] == pytest.approx(1.01)
    assert pd.isna(nav.iloc[2])
    assert pd.isna(nav.iloc[3])


def test_resolve_settle_date_raises_when_calendar_row_missing(tmp_path: Path) -> None:
    from importlib.util import module_from_spec, spec_from_file_location

    script = Path(__file__).resolve().parents[1] / ".github/scripts/resolve_paper_settle_date.py"
    spec = spec_from_file_location("resolve_paper_settle_date", script)
    assert spec and spec.loader
    mod = module_from_spec(spec)
    spec.loader.exec_module(mod)

    cal = tmp_path / "cal.parquet"
    pd.DataFrame([{"trade_date": "2025-12-30", "is_open": 1}]).to_parquet(cal, index=False)
    with pytest.raises(mod.CalendarCoverageError):
        mod._last_open_on_or_before(cal, "2026-01-02")

    missing = tmp_path / "missing.parquet"
    with pytest.raises(mod.CalendarCoverageError, match="file missing"):
        mod._last_open_on_or_before(missing, "2026-01-02")