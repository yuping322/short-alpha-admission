from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

import pull_gdhs_data
from short_alpha_admission.market_data import DataRequest, LocalTushareProvider


def _raw() -> pd.DataFrame:
    return pd.DataFrame({
        "stock_code": ["600000.SH", "600000.SH"],
        "ann_date": ["2025-04-20", "2025-05-02"],
        "end_date": ["2025-03-31", "2025-04-30"],
        "holder_num": [1_000.0, 800.0],
    })


def _calendar() -> pd.DataFrame:
    return pd.DataFrame({
        "trade_date": pd.to_datetime([
            "2025-03-31", "2025-04-18", "2025-04-21", "2025-05-02", "2025-05-06",
        ])
    })


def _top10_raw() -> pd.DataFrame:
    return pd.DataFrame({
        "stock_code": ["600000.SH", "600000.SH", "600000.SH"],
        "ann_date": ["2025-04-25"] * 3,
        "end_date": ["2025-03-31"] * 3,
        "holder_name": ["A", "B", "C"],
        "hold_amount": [300.0, 200.0, 100.0],
        "hold_ratio": [30.0, 20.0, 10.0],
    })


def test_gdhs_becomes_visible_on_announcement_not_report_period() -> None:
    daily = pull_gdhs_data.rebuild(_raw(), _calendar())

    assert daily["trade_date"].min() == pd.Timestamp("2025-04-21")
    first = daily.iloc[0]
    assert first["source_ann_date"] == pd.Timestamp("2025-04-20")
    assert first["source_end_date"] == pd.Timestamp("2025-03-31")
    assert first["gdhs_count_current"] == 1_000.0
    assert pd.isna(first["gdhs_change_pct"])

    second = daily.loc[daily["trade_date"].eq(pd.Timestamp("2025-05-02"))].iloc[0]
    assert second["gdhs_count_current"] == 800.0
    assert second["holder_number_1q"] == 1_000.0
    assert round(second["gdhs_change_pct"], 8) == -20.0
    assert daily["source_ann_date"].le(daily["trade_date"]).all()


def test_gdhs_provider_preserves_pit_evidence_and_count_units(tmp_path: Path) -> None:
    data_root = tmp_path / "data" / "tushare"
    data_root.mkdir(parents=True)
    pull_gdhs_data.rebuild(_raw(), _calendar()).to_parquet(
        data_root / "gdhs_daily_rebuilt.parquet", index=False
    )
    provider = LocalTushareProvider(tmp_path, strict=True)
    frame = provider.read(
        "gdhs.daily",
        DataRequest.build("2025-04-01", "2025-05-06", ["sh.600000"]),
    )

    assert {"source_ann_date", "source_end_date", "gdhs_age_days"}.issubset(frame.columns)
    assert frame["gdhs_count_current"].max() == 1_000.0
    assert frame["source_ann_date"].le(frame["trade_date"]).all()
    read = provider.snapshot()["reads"][-1]
    assert read["status"] == "WARN"
    assert "announcement_date_pit" in read["issues"]
    assert "top10_pit_unavailable" in read["issues"]


def test_top10_concentration_uses_its_own_announcement_date() -> None:
    daily = pull_gdhs_data.rebuild(_raw(), _calendar(), _top10_raw())
    before = daily.loc[daily["trade_date"].eq(pd.Timestamp("2025-04-21"))].iloc[0]
    after = daily.loc[daily["trade_date"].eq(pd.Timestamp("2025-05-02"))].iloc[0]

    assert pd.isna(before["top10_total_ratio"])
    assert after["top10_source_ann_date"] == pd.Timestamp("2025-04-25")
    assert after["top10_total_ratio"] == 60.0
    assert after["top10_top1_ratio"] == 30.0
    assert round(after["top10_herfindahl"], 8) == round((0.5 ** 2) + ((1 / 3) ** 2) + ((1 / 6) ** 2), 8)


def test_gdhs_rebuild_fails_before_staging_when_disk_is_too_full(
    tmp_path: Path, monkeypatch,
) -> None:
    class Usage:
        free = 1024 ** 3

    monkeypatch.setattr(pull_gdhs_data.shutil, "disk_usage", lambda _: Usage())

    with pytest.raises(RuntimeError, match="insufficient free disk"):
        pull_gdhs_data.ensure_free_space(tmp_path, 2.0)


def test_gdhs_retry_reuses_an_atomic_panel_that_already_covers_date(tmp_path: Path) -> None:
    path = tmp_path / "gdhs.parquet"
    pd.DataFrame({
        "trade_date": pd.to_datetime(["2026-07-28", "2026-07-29"]),
        "source_ann_date": pd.to_datetime(["2026-07-18", "2026-07-18"]),
        "gdhs_count_current": [1000.0, 1000.0],
    }).to_parquet(path, index=False)

    assert pull_gdhs_data.rebuilt_panel_is_current(path, "2026-07-29") is True
    assert pull_gdhs_data.rebuilt_panel_is_current(path, "2026-07-30") is False
