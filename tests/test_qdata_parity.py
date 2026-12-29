from datetime import date

import pandas as pd
import pytest

from scripts import review_qdata_parity as audit
from short_alpha_admission.market_data.contracts import DataContractError, DataRequest
from short_alpha_admission_extensions.data_sources.qdata_provider import (
    QDataProvider,
    StockDailyUnitError,
)


def bar(**overrides):
    return {
        "stock_code": "sz.000001",
        "trade_date": pd.Timestamp("2026-09-10"),
        "open": 10.0,
        "high": 10.5,
        "low": 9.5,
        "close": 10.0,
        "volume_shares": 1000.0,
        "amount_cny": 10000.0,
        "vwap": 10.0,
        **overrides,
    }


def test_same_stock_and_date_only():
    left = pd.DataFrame([bar(), bar(stock_code="sh.600000")])
    assert audit.compare(left, left.iloc[::-1])["status"] == "MATCH"
    right = left.copy()
    right.loc[1, "trade_date"] += pd.Timedelta(days=1)
    report = audit.compare(left, right)
    assert report["status"] == "DIFFERENT"
    assert report["only_local"] == report["only_qdata"] == report["matched_keys"] == 1
    with pytest.raises(ValueError, match="Duplicate"):
        audit.compare(left, pd.concat([right, right]))
    with pytest.raises(ValueError, match="No matching"):
        audit.compare(left.iloc[:1], right.iloc[1:])


def test_fields_and_non_finite_values():
    local = pd.DataFrame([bar()])
    qdata = pd.DataFrame(
        [bar(volume_shares=10, amount_cny=10, vwap=1, open=float("inf"))]
    )
    report = audit.compare(local, qdata)
    assert report["status"] == "DIFFERENT"
    fields = report["fields"]
    assert fields["volume_shares"]["median_qdata_over_local"] == 0.01
    assert fields["amount_cny"]["median_qdata_over_local"] == 0.001
    assert fields["vwap"]["median_qdata_over_local"] == 0.1
    assert fields["open"]["mismatches"] == 1
    assert fields["close"]["mismatches"] == 0


@pytest.mark.parametrize(
    "bad",
    [
        dict(volume_shares=10, amount_cny=10, vwap=1),
        dict(amount_cny=1000),
        dict(volume_shares=10),
        dict(vwap=1),
        dict(vwap=10.4),  # Within the range but inconsistent with turnover.
        dict(amount_cny=float("nan")),
        dict(adjust="qfq"),
    ],
)
def test_unit_error_never_falls_back_or_caches(tmp_path, monkeypatch, bad):
    monkeypatch.delenv("QDATA_SNAPSHOT_ID", raising=False)
    path = tmp_path / "stock_daily.parquet"
    pd.DataFrame([bar(**bad)]).to_parquet(path)
    reader = QDataProvider(
        tmp_path, qdata_root=tmp_path, fallback_to_local_tushare=True
    )
    with pytest.raises(StockDailyUnitError):
        reader.read("stock_daily", DataRequest())
    assert reader.snapshot()["fallback_datasets"] == []
    pd.DataFrame([bar()]).to_parquet(path)
    assert reader.read("stock_daily", DataRequest()).vwap.tolist() == [10.0]


def test_rounded_flat_bar_and_zero_volume(tmp_path, monkeypatch):
    monkeypatch.delenv("QDATA_SNAPSHOT_ID", raising=False)
    rows = [
        bar(high=10, low=10, amount_cny=9999.5),
        bar(stock_code="sh.600000", volume_shares=0, amount_cny=0, vwap=None),
    ]
    pd.DataFrame(rows).to_parquet(tmp_path / "stock_daily.parquet")
    reader = QDataProvider(
        tmp_path, qdata_root=tmp_path, fallback_to_local_tushare=False
    )
    assert len(reader.read("stock_daily", DataRequest())) == 2


def test_review_disables_fallback(tmp_path, monkeypatch):
    monkeypatch.delenv("QDATA_SNAPSHOT_ID", raising=False)
    day = date(2026, 9, 10)
    with pytest.raises(DataContractError, match="qdata table unavailable"):
        audit.review(tmp_path, tmp_path / "absent", day, day)


@pytest.mark.parametrize("legacy", [True, False])
def test_published_snapshot_diagnostics(tmp_path, monkeypatch, legacy):
    pytest.importorskip("qdata", minversion="2.0")
    from qdata.ingestion import IngestionService

    monkeypatch.delenv("QDATA_SNAPSHOT_ID", raising=False)
    root = tmp_path / "published"
    service = IngestionService(root)
    service.register_contracts()
    frame = (
        pd.DataFrame([bar()])
        .rename(
            columns={
                "stock_code": "symbol",
                "trade_date": "date",
                "volume_shares": "volume",
                "amount_cny": "amount",
            }
        )
        .drop(columns="vwap")
        .assign(symbol="000001.SZ", adjust="none")
    )
    if legacy:
        frame = frame.assign(volume=10.0, amount=10.0)
    rec = service.materializer.materialize("stock_daily", "2026", frame)
    sid = service.catalog.create_snapshot(
        [
            dict(
                dataset="stock_daily",
                partition_value="2026",
                version_id=rec["version_id"],
                path=rec["path"],
            )
        ]
    )
    monkeypatch.setattr(
        audit.LocalTushareProvider, "read", lambda *_: pd.DataFrame([bar()])
    )
    day = date(2026, 9, 10)
    report = audit.review(tmp_path, root, day, day)
    assert report["status"] == ("REJECTED" if legacy else "MATCH")
    assert bool(report["provider_rejection"]) is legacy
    assert report["qdata_snapshot_id"] == sid
    assert not report["fallback_datasets"]
    assert not report["fallback_to_local_tushare"]
    assert report["fields"]["vwap"]["median_qdata_over_local"] == (
        0.1 if legacy else 1.0
    )
