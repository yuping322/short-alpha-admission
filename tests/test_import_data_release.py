from __future__ import annotations

import pytest

from tools.import_data_release import run_import


def test_import_manifest_uses_provider_layout_and_includes_financial_pit(tmp_path):
    source = tmp_path / "source"
    destination = tmp_path / "destination"
    (source / "stocks").mkdir(parents=True)
    (source / "stocks" / "stock_daily_full.parquet").write_bytes(b"stock")
    (source / "tushare" / "fina_indicator").mkdir(parents=True)
    (source / "tushare" / "fina_indicator" / "sh_600000.parquet").write_bytes(b"fina")

    manifest = run_import(source, destination, {"stock_daily", "fina_indicator"}, dry_run=True)
    rows = {row["dataset_id"]: row for row in manifest["datasets"]}
    assert rows["stock_daily"]["relative_path"] == "stocks/stock_daily_full.parquet"
    assert rows["stock_daily"]["found_in_source"] is True
    assert rows["fina_indicator"]["found_in_source"] is True


def test_import_rejects_source_destination_alias(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    with pytest.raises(ValueError, match="same directory"):
        run_import(source, source, None, dry_run=True)
