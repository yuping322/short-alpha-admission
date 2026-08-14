from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from short_alpha_admission_extensions.data_sources import gdhs_refresh
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission_extensions.data_sources.local_tushare import LocalTushareProvider
from short_alpha_admission_extensions.strategies.factor_utils import (
    merge_complete_features,
    merge_required_features,
)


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
    daily = gdhs_refresh.rebuild(_raw(), _calendar())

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
    gdhs_refresh.rebuild(_raw(), _calendar()).to_parquet(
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
    daily = gdhs_refresh.rebuild(_raw(), _calendar(), _top10_raw())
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

    monkeypatch.setattr(gdhs_refresh.shutil, "disk_usage", lambda _: Usage())

    with pytest.raises(RuntimeError, match="insufficient free disk"):
        gdhs_refresh.ensure_free_space(tmp_path, 2.0)


def test_gdhs_retry_reuses_an_atomic_panel_that_already_covers_date(tmp_path: Path) -> None:
    path = tmp_path / "gdhs.parquet"
    pd.DataFrame({
        "trade_date": pd.to_datetime(["2026-07-28", "2026-07-29"]),
        "source_ann_date": pd.to_datetime(["2026-07-18", "2026-07-18"]),
        "gdhs_count_current": [1000.0, 1000.0],
    }).to_parquet(path, index=False)

    assert gdhs_refresh.rebuilt_panel_is_current(path, "2026-07-29") is True
    assert gdhs_refresh.rebuilt_panel_is_current(path, "2026-07-30") is False


def test_gdhs_raw_refresh_receipt_is_separate_from_daily_panel_coverage(tmp_path: Path) -> None:
    receipt = tmp_path / "tushare" / "gdhs_refresh_receipt.json"
    receipt.parent.mkdir(parents=True)
    receipt.write_text(
        '{"status":"PASS","observed_at":"2026-08-12T20:00:00+08:00",'
        '"holdernumber_complete":true,"top10_complete":true}',
        encoding="utf-8",
    )

    assert gdhs_refresh.raw_refresh_is_current(tmp_path, "2026-08-12") is True
    assert gdhs_refresh.raw_refresh_is_current(tmp_path, "2026-08-13") is False


def test_gdhs_refresh_universe_excludes_delisted_and_not_yet_listed_stocks(tmp_path: Path) -> None:
    master = tmp_path / "tushare" / "stock_basic"
    master.mkdir(parents=True)
    pd.DataFrame({
        "stock_code": ["sz.000001", "sz.000002", "sz.000003"],
        "list_date": ["19910403", "19910403", "20260813"],
        "delist_date": [None, "20260811", None],
    }).to_parquet(master / "static.parquet", index=False)

    frame = gdhs_refresh._load_stock_basic(tmp_path, "2026-08-12")

    assert frame["stock_code"].tolist() == ["sz.000001"]


def test_gdhs_factor_merge_blocks_partial_stock_date_coverage() -> None:
    panel = pd.DataFrame({
        "stock_code": ["sh.600000", "sz.000001"],
        "trade_date": pd.to_datetime(["2026-07-29", "2026-07-29"]),
    })
    incomplete = pd.DataFrame({
        "stock_code": ["sh.600000"],
        "trade_date": pd.to_datetime(["2026-07-29"]),
        "gdhs_count_current": [1000.0],
        "top10_herfindahl": [0.2],
        "gdhs_change_pct": [-3.0],
    })

    with pytest.raises(ValueError, match="gdhs.daily coverage is incomplete"):
        merge_complete_features(
            panel,
            incomplete,
            ["gdhs_count_current", "top10_herfindahl", "gdhs_change_pct"],
            dataset_id="gdhs.daily",
        )


def test_required_feature_key_coverage_allows_source_defined_null_values() -> None:
    panel = pd.DataFrame({
        "stock_code": ["sh.600000", "sz.000001"],
        "trade_date": pd.to_datetime(["2026-07-29", "2026-07-29"]),
    })
    fundamentals = panel.assign(pe=[8.0, float("nan")])

    merged = merge_required_features(
        panel, fundamentals, ["pe"], dataset_id="daily_basic",
        coverage="complete_keys",
    )

    assert len(merged) == 2
    assert merged["pe"].isna().sum() == 1


def test_required_feature_key_coverage_still_blocks_missing_source_rows() -> None:
    panel = pd.DataFrame({
        "stock_code": ["sh.600000", "sz.000001"],
        "trade_date": pd.to_datetime(["2026-07-29", "2026-07-29"]),
    })
    incomplete = panel.iloc[:1].assign(pe=[8.0])

    with pytest.raises(ValueError, match="daily_basic coverage is incomplete"):
        merge_required_features(
            panel, incomplete, ["pe"], dataset_id="daily_basic",
            coverage="complete_keys",
        )


def test_available_feature_coverage_excludes_only_unevidenced_candidates() -> None:
    panel = pd.DataFrame({
        "stock_code": ["sh.600000", "sz.000001"],
        "trade_date": pd.to_datetime(["2026-07-29", "2026-07-29"]),
    })
    sparse = panel.iloc[:1].assign(gdhs_count_current=[1000.0])

    merged = merge_required_features(
        panel, sparse, ["gdhs_count_current"], dataset_id="gdhs.daily",
        coverage="available",
    )

    assert merged["stock_code"].tolist() == ["sh.600000"]
