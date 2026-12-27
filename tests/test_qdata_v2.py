"""Exercise the production reader against a portable publication without DuckDB."""

import pandas as pd
import pytest


@pytest.fixture
def lake(tmp_path, monkeypatch):
    monkeypatch.delenv("QDATA_SNAPSHOT_ID", raising=False)
    pytest.importorskip("qdata", minversion="2.0")
    from qdata.ingestion import IngestionService

    service = IngestionService(tmp_path)
    service.register_contracts()
    dates = pd.date_range("2026-12-24", periods=2)
    keys = {"symbol": ["000001.SZ"] * 2, "date": dates}
    frames = {
        "stock_daily": pd.DataFrame(
            {
                **keys,
                "open": 10.0,
                "high": 11.0,
                "low": 9.0,
                "close": [10.0, 11.0],
                "amount": 100000.0,
                "volume": 10000.0,
                "adjust": "none",
            }
        ),
        "adj_factor": pd.DataFrame({**keys, "adj_factor": [1.0, 2.0]}),
        "trading_calendar": pd.DataFrame({"date": dates, "is_trading_day": True}),
        "financial_income": pd.DataFrame(
            {
                "symbol": keys["symbol"],
                "report_date": pd.Timestamp("2026-09-30"),
                "pub_date": dates,
                "operating_revenue": [12.0, 999.0],
            }
        ),
    }
    parts = []
    for name, frame in frames.items():
        rec = service.materializer.materialize(name, "2026", frame)
        parts.append(
            {
                "dataset": name,
                "partition_value": "2026",
                "version_id": rec["version_id"],
                "path": rec["path"],
            }
        )
    sid = service.catalog.create_snapshot(parts)
    (tmp_path / "catalog").rename(tmp_path / "offline")
    old = tmp_path / "market_data" / "daily" / "stock_daily"
    old.mkdir(parents=True)
    frames["stock_daily"].assign(close=777.0).to_parquet(old / "2026.parquet")
    return tmp_path, sid


def test_v2_saa(lake, monkeypatch):
    from short_alpha_admission_extensions.data_sources.qdata_provider import (
        DataRequest,
        QDataProvider,
    )

    from short_alpha_admission.config.app import (
        _read_trade_calendar_frame,
        resolve_trade_calendar_path,
    )

    root, sid = lake
    monkeypatch.setenv("QDATA_MARKET_DATA_DIR", str(root / "market_data"))
    monkeypatch.delenv("QDATA_ROOT", raising=False)
    reader = QDataProvider(root, fallback_to_local_tushare=False)
    calendar = resolve_trade_calendar_path(root)
    (root / "snapshots/CURRENT").write_text("broken")
    assert _read_trade_calendar_frame(calendar).is_open.tolist() == [1, 1]
    request = DataRequest(start="2026-12-24", end="2026-12-24")
    prices = reader.read("stock_daily", request)
    assert prices.close.tolist() == prices.vwap.tolist() == [10.0]
    assert reader.read("trade_calendar", request).is_open.tolist() == [1]
    assert reader._try_read_qdata("financial_income", request)[
        0
    ].operating_revenue.tolist() == [12.0]
    assert reader.snapshot()["qdata_snapshot_id"] == sid
    assert not reader.snapshot()["fallback_datasets"]
    with pytest.raises(FileNotFoundError):
        QDataProvider(root)
    reader.source_files("stock_daily")[0].rename(root / "missing.parquet")
    with pytest.raises(RuntimeError, match="Unreadable"):
        reader.read("stock_daily", DataRequest(end="2026-12-25"))
