from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from ops.record_existing_pit_receipts import record_receipts, verify_recorded_receipt
from short_alpha_admission.refresh.receipts import append_receipt, load_ledger, receipt_for


def _sources(root: Path) -> None:
    tushare = root / "tushare"
    (tushare / "index_weight").mkdir(parents=True)
    (tushare / "fina_indicator").mkdir()
    pd.DataFrame({
        "stock_code": ["sz.000001"], "trade_date": pd.to_datetime(["2026-07-23"]),
        "source_ann_date": pd.to_datetime(["2026-07-18"]),
        "source_end_date": pd.to_datetime(["2026-06-30"]), "gdhs_count_current": [1000],
    }).to_parquet(tushare / "gdhs_daily_rebuilt.parquet", index=False)
    pd.DataFrame({
        "snapshot_date": pd.to_datetime(["2026-06-30"]),
        "stock_code": ["sz.000001"], "weight": [0.1],
    }).to_parquet(tushare / "index_weight" / "csi1000_pit.parquet", index=False)
    pd.DataFrame({
        "stock_code": ["sz.000001"], "pub_date": pd.to_datetime(["2026-04-30"]),
        "stat_date": pd.to_datetime(["2026-03-31"]),
    }).to_parquet(tushare / "fina_indicator" / "sz_000001.parquet", index=False)
    (tushare / "gdhs_refresh_receipt.json").write_text(json.dumps({
        "status": "PASS", "observed_at": "2026-07-23T19:00:00+08:00",
        "holdernumber_complete": True, "top10_complete": True,
    }), encoding="utf-8")
    (tushare / "fina_indicator_refresh_receipt.json").write_text(json.dumps({
        "status": "PASS", "observed_at": "2026-07-23T19:00:00+08:00",
        "complete": True,
    }), encoding="utf-8")


def test_record_receipts_validates_and_records_same_day_after_close(tmp_path: Path) -> None:
    _sources(tmp_path)
    now = datetime(2026, 7, 23, 19, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    evidence = record_receipts(tmp_path, "2026-07-23", now=now)
    assert set(evidence["datasets"]) == {"gdhs_daily", "fina_indicator", "universe_csi1000_pit"}
    payload = json.loads((tmp_path / "source_publish_times.json").read_text(encoding="utf-8"))
    assert receipt_for(payload, "gdhs_daily", "2026-07-23")["published_at"] == "2026-07-23T19:30:00+08:00"
    assert (tmp_path / "pit_receipts" / "trade_date=2026-07-23.json").is_file()

    recovered = verify_recorded_receipt(tmp_path, "2026-07-23")
    assert recovered["observed_at"] == "2026-07-23T19:30:00+08:00"


def test_record_receipts_refuses_backdating(tmp_path: Path) -> None:
    _sources(tmp_path)
    now = datetime(2026, 7, 24, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    with pytest.raises(RuntimeError, match="same trade date"):
        record_receipts(tmp_path, "2026-07-23", now=now)


def test_historical_catchup_requires_a_preserved_same_day_receipt(tmp_path: Path) -> None:
    _sources(tmp_path)
    with pytest.raises(RuntimeError, match="historical PIT receipt"):
        verify_recorded_receipt(tmp_path, "2026-07-23")


def test_late_catchup_receipt_records_real_observation_time_without_backdating(tmp_path: Path) -> None:
    _sources(tmp_path)
    now = datetime(2026, 7, 24, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))

    evidence = record_receipts(
        tmp_path, "2026-07-23", now=now, allow_historical_catchup=True,
    )

    assert evidence["observed_at"] == "2026-07-24T10:00:00+08:00"
    assert evidence["same_day_observation"] is False
    assert evidence["evidence_class"] == "historical_catchup"
    assert verify_recorded_receipt(tmp_path, "2026-07-23") == evidence


def test_receipt_idempotency_uses_the_renamed_artifact_hash() -> None:
    receipt = {
        "attempt_id": "attempt-1", "published_at": "2026-07-23T19:30:00+08:00",
        "trade_date": "2026-07-23", "artifact_sha256": "artifact-a",
    }
    payload = append_receipt({}, "stock_daily", receipt)
    payload = append_receipt(payload, "stock_daily", receipt)
    attempts = payload["datasets"]["stock_daily"]["by_trade_date"]["2026-07-23"]
    assert attempts == [receipt]


def test_receipt_ledger_rejects_pre_v2_shape() -> None:
    with pytest.raises(ValueError, match="source_receipts/2.0"):
        load_ledger({"stock_daily": {"trade_date": "2026-07-23"}})
