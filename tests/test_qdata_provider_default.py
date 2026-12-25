"""Tests for qdata as default SAA provider with switchable local_tushare fallback."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from short_alpha_admission.config.app import resolve_trade_calendar_path
from short_alpha_admission.market_data.contracts import DataRequest
from short_alpha_admission_extensions.config import _mapping
from short_alpha_admission_extensions.data_sources import (
    DataSourceCatalog,
    LocalTushareProvider,
    QDataProvider,
)


def test_default_provider_is_qdata_and_can_switch_to_local_tushare(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SAA_DATA_PROVIDER", raising=False)
    catalog = DataSourceCatalog()
    assert catalog.default_provider_id == "qdata"

    cfg = SimpleNamespace(root=str(tmp_path), strict=True)
    prov_default = catalog.provider_factory("default", root=tmp_path, project_root=tmp_path, config=cfg)
    assert isinstance(prov_default, QDataProvider)
    assert prov_default.provider_id == "qdata"

    # Explicit switch via provider_id
    prov_legacy = catalog.provider_factory("local_tushare", root=tmp_path, project_root=tmp_path, config=cfg)
    assert isinstance(prov_legacy, LocalTushareProvider)
    assert prov_legacy.provider_id == "local_tushare"

    # Emergency switch via env var SAA_DATA_PROVIDER
    monkeypatch.setenv("SAA_DATA_PROVIDER", "local_tushare")
    prov_env = catalog.provider_factory("default", root=tmp_path, project_root=tmp_path, config=cfg)
    assert type(prov_env) is LocalTushareProvider
    payload = _mapping("paper_roster_v1", project_root=tmp_path)
    assert payload["data"]["provider"] == "local_tushare"


def test_qdata_provider_reads_qdata_lake_and_falls_back_to_local_tushare(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    qdata_root = tmp_path / "qdata_lake"
    cal_dir = qdata_root / "market_data" / "meta"
    cal_dir.mkdir(parents=True)
    pd.DataFrame(
        {"date": ["2025-01-02", "2025-01-03"], "is_open": [1, 1]}
    ).to_parquet(cal_dir / "trading_calendar.parquet", index=False)

    monkeypatch.setenv("QDATA_ROOT", str(qdata_root))
    assert resolve_trade_calendar_path(tmp_path / "data") == cal_dir / "trading_calendar.parquet"

    stock_dir = qdata_root / "market_data" / "daily" / "stock_daily"
    stock_dir.mkdir(parents=True)
    pd.DataFrame(
        {
            "date": ["2025-01-02"],
            "symbol": ["000001.SZ"],
            "open": [10.0],
            "high": [10.5],
            "low": [9.8],
            "close": [10.2],
            "volume": [100000.0],
            "amount": [1020000.0],
        }
    ).to_parquet(stock_dir / "2025.parquet", index=False)

    prov = QDataProvider(tmp_path / "data", qdata_root=qdata_root, strict=False)
    df = prov.read("stock_daily", DataRequest.build("2025-01-01", "2025-01-10"))
    assert len(df) == 1
    assert df.loc[0, "stock_code"] == "sz.000001"
    snap = prov.snapshot()
    assert snap["provider_id"] == "qdata"
    assert "stock_daily" in snap["qdata_datasets"]
