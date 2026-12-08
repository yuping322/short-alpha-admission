from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from short_alpha_admission_extensions.research.panels import (
    benchmarks_from_index_daily,
    engines_from_standalone,
    five_factors_from_local_data,
    load_panel_paths,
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


def test_engines_require_distinct_scenario_id(tmp_path: Path) -> None:
    rows = pd.DataFrame([
        {"strategy_id": "panic_rebound_v1", "trade_date": "2024-01-02", "net_return": 0.01, "scenario_id": "a"},
        {"strategy_id": "panic_rebound_v1", "trade_date": "2024-01-02", "net_return": 0.02, "scenario_id": "b"},
    ])
    path = tmp_path / "standalone_strategy_daily_pnl.parquet"
    rows.to_parquet(path, index=False)
    with pytest.raises(ValueError, match="multiple scenario_id"):
        engines_from_standalone(
            path,
            strategy_ids=("panic_rebound_v1",),
        )


def test_five_factors_from_stock_daily_full_parquet(tmp_path: Path) -> None:
    data = tmp_path / "data"
    stock_dir = data / "stocks"
    stock_dir.mkdir(parents=True)
    dates = pd.bdate_range("2024-01-02", periods=280)
    codes = [f"sh.{600000 + i:06d}" for i in range(100)]
    stock_rows = []
    for code in codes:
        for i, day in enumerate(dates):
            stock_rows.append({
                "stock_code": code,
                "trade_date": day,
                "pct_change": 0.5 + (i % 3) * 0.1,
            })
    pd.DataFrame(stock_rows).to_parquet(stock_dir / "stock_daily_full.parquet", index=False)
    basic_dir = data / "tushare" / "daily_basic"
    basic_dir.mkdir(parents=True)
    basic_rows = []
    for code in codes:
        for day in dates:
            basic_rows.append({
                "stock_code": code,
                "trade_date": day,
                "pb": 1.5,
                "circ_mv": 1e9,
            })
    pd.DataFrame(basic_rows).to_parquet(basic_dir / "all_daily_basic.parquet", index=False)
    idx = pd.DataFrame({
        "000300.SH": 0.001,
        "000852.SH": 0.0012,
    }, index=dates)
    factors = five_factors_from_local_data(data, "2024-07-01", "2024-09-30", market_factors=idx)
    assert list(factors.columns) == ["MKT", "SMB", "HML", "MOM", "LOWVOL"]
    assert len(factors) > 20


def test_write_panel_bundle_manifest(tmp_path: Path) -> None:
    idx = pd.bdate_range("2024-01-02", periods=3)
    root = tmp_path / "panels"
    root.mkdir()
    (root / "engines.csv").write_text("stale\n", encoding="utf-8")
    write_panel_bundle(
        root,
        engines=None,
        benchmarks=pd.DataFrame({"000300.SH": 0.001}, index=idx),
        factors=None,
    )
    assert (root / "benchmarks.csv").is_file()
    assert not (root / "engines.csv").exists()
    engines, benchmarks, factors = load_panel_paths(root)
    assert engines is None and benchmarks is not None and factors is None
    manifest = (root / "manifest.json").read_text(encoding="utf-8")
    assert "pure_alpha_panels/1.0" in manifest