from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from short_alpha_admission_extensions.research.panels import (
    benchmarks_from_index_daily,
    engines_from_standalone,
    write_panel_bundle,
)


def test_engines_from_standalone_pivots_wide(tmp_path: Path) -> None:
    rows = pd.DataFrame([
        {"strategy_id": "panic_rebound_v1", "trade_date": "2024-01-02", "net_return": 0.01},
        {"strategy_id": "pead_profit_gap_v1", "trade_date": "2024-01-02", "net_return": 0.02},
    ])
    path = tmp_path / "standalone_strategy_daily_pnl.parquet"
    rows.to_parquet(path, index=False)
    wide = engines_from_standalone(path, strategy_ids=("panic_rebound_v1", "pead_profit_gap_v1"))
    assert list(wide.columns) == ["panic_rebound_v1", "pead_profit_gap_v1"]
    assert wide.loc[pd.Timestamp("2024-01-02"), "panic_rebound_v1"] == pytest.approx(0.01)


def test_benchmarks_from_index_daily_returns_changes() -> None:
    frame = pd.DataFrame({
        "ts_code": ["000300.SH", "000300.SH"],
        "trade_date": ["2024-01-02", "2024-01-03"],
        "close": [100.0, 102.0],
    })
    bench = benchmarks_from_index_daily(frame)
    assert bench.loc[pd.Timestamp("2024-01-03"), "000300.SH"] == pytest.approx(0.02)


def test_write_panel_bundle_manifest(tmp_path: Path) -> None:
    idx = pd.bdate_range("2024-01-02", periods=3)
    write_panel_bundle(
        tmp_path / "panels",
        engines=None,
        benchmarks=pd.DataFrame({"000300.SH": 0.001}, index=idx),
        factors=None,
    )
    assert (tmp_path / "panels" / "benchmarks.csv").is_file()
    manifest = (tmp_path / "panels" / "manifest.json").read_text(encoding="utf-8")
    assert "pure_alpha_panels/1.0" in manifest