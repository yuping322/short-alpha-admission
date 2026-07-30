from __future__ import annotations

from pathlib import Path
import json
from types import SimpleNamespace
import sys

import pandas as pd

from short_alpha_admission.refresh.orchestrator import DailyRefresh
from short_alpha_admission.refresh.normalize import normalize
from short_alpha_admission.refresh.sources import (
    AksharePCRSource,
    EmbeddedE5CFactorSource,
    RoutedSource,
    TushareDailySource,
)
from short_alpha_admission.refresh.validate import validate
from short_alpha_admission.refresh.publish import _merge, commit_staged_publications, publish_dataset
from short_alpha_admission.market_data import DataRequest, LocalTushareProvider
from short_alpha_admission.refresh.receipts import receipt_for
from ops.daily_refresh import _record_lhb_alert


class FakeTushare:
    source_id = "fake_tushare"

    def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
        day = pd.Timestamp(trade_date)
        if dataset_id == "trade_calendar":
            return pd.DataFrame({
                "exchange": ["SSE", "SSE"],
                "trade_date": [day, day + pd.Timedelta(days=1)],
                "is_open": [1, 1],
                "pretrade_date": [day - pd.Timedelta(days=1), day],
            })
        if dataset_id == "benchmark_csi1000":
            return pd.DataFrame({"ts_code": ["000852.SH"], "trade_date": [day], "close": [1000.0], "pct_chg": [1.0], "open": [990.0], "high": [1001.0], "low": [989.0]})
        if dataset_id == "lhb_detail_summary":
            return pd.DataFrame({
                "代码": ["600000", "600000"], "上榜日": [day, day],
                "上榜原因": ["日涨幅偏离值达到7%的前五只证券", "日换手率达到20%的前五只证券"],
                "龙虎榜净买额": [10_000_000.0, 8_000_000.0], "流通市值": [1e9, 1e9],
                "净买额占总成交比": [10.0, 8.0], "涨跌幅": [3.0, 3.0], "换手率": [5.0, 5.0],
                "解读": ["机构买入", "普通席位买入"],
            })
        base = {"ts_code": ["600000.SH", "000001.SZ"], "trade_date": [day, day]}
        if dataset_id == "stock_daily":
            return pd.DataFrame({**base, "open": [10.0, 11.0], "high": [11.0, 12.0], "low": [9.0, 10.0], "close": [10.5, 11.5], "vol": [100.0, 100.0], "amount": [105.0, 115.0], "pct_chg": [1.0, 2.0]})
        if dataset_id == "stk_limit":
            return pd.DataFrame({**base, "pre_close": [10.0, 11.0], "up_limit": [11.0, 12.1], "down_limit": [9.0, 9.9]})
        if dataset_id == "daily_basic":
            return pd.DataFrame({**base, "close": [10.5, 11.5], "pb": [1.0, 1.1], "circ_mv": [100.0, 200.0], "turnover_rate_f": [2.0, 3.0]})
        if dataset_id == "moneyflow":
            return pd.DataFrame({**base, "net_mf_amount": [10.0, -5.0], "net_mf_vol": [100.0, -50.0]})
        raise KeyError(dataset_id)


def test_akshare_pcr_uses_current_tushare_option_tape_when_sse_schema_breaks(monkeypatch) -> None:
    def broken_sse(**_kwargs):
        raise KeyError("SSE aggregate payload schema changed")

    class OptionTape:
        def opt_daily(self, **_kwargs) -> pd.DataFrame:
            return pd.DataFrame({"ts_code": ["10000001.SH", "10000002.SH", "10000003.SH"], "vol": [100.0, 40.0, 60.0]})

        def opt_basic(self, **_kwargs) -> pd.DataFrame:
            return pd.DataFrame({"ts_code": ["10000001.SH", "10000002.SH", "10000003.SH"], "call_put": ["C", "P", "P"]})

    monkeypatch.setitem(sys.modules, "akshare", SimpleNamespace(option_daily_stats_sse=broken_sse))
    result = AksharePCRSource(tushare_pro=OptionTape()).fetch("option_pcr", "2026-07-21")
    assert result.loc[0, "option_symbol"] == "SSE_ALL"
    assert result.loc[0, "call_volume"] == 100.0
    assert result.loc[0, "put_volume"] == 100.0
    assert result.loc[0, "pcr_volume"] == 1.0


def test_pcr_fallback_returns_empty_for_changed_tushare_schema(monkeypatch) -> None:
    class BrokenOptionTape:
        def opt_daily(self, **_kwargs) -> pd.DataFrame:
            return pd.DataFrame({"contract": ["10000001.SH"]})

        def opt_basic(self, **_kwargs) -> pd.DataFrame:
            return pd.DataFrame({"ts_code": ["10000001.SH"]})

    monkeypatch.setitem(
        sys.modules,
        "akshare",
        SimpleNamespace(option_daily_stats_sse=lambda **_kwargs: pd.DataFrame()),
    )

    result = AksharePCRSource(tushare_pro=BrokenOptionTape()).fetch("option_pcr", "2026-07-21")

    assert result.empty


def test_refresh_publishes_a_complete_core_release(tmp_path: Path) -> None:
    result = DailyRefresh(tmp_path, FakeTushare()).run("2026-07-17")
    assert result.status == "DATA_READY"
    assert (result.output_dir / "manifest.json").exists()
    assert (result.output_dir / "publish_progress.json").exists()
    assert (tmp_path / "data" / "daily_refresh" / "stock_daily" / "trade_date=2026-07-17.parquet").exists()
    assert (tmp_path / "data" / "daily_refresh" / "stk_limit" / "trade_date=2026-07-17.parquet").exists()
    assert (tmp_path / "data" / "benchmark" / "benchmark_csi1000.parquet").exists()
    receipts = json.loads((tmp_path / "data" / "source_publish_times.json").read_text(encoding="utf-8"))
    assert set(receipts["datasets"]) >= {"daily_basic", "moneyflow", "stock_daily"}
    assert receipt_for(receipts, "lhb_detail_summary", "2026-07-17")["trade_date"] == "2026-07-17"
    first = pd.read_parquet(tmp_path / "data" / "daily_refresh" / "stock_daily" / "trade_date=2026-07-17.parquet")
    assert first.loc[0, "stock_code"] == "sh.600000"
    assert first.loc[0, "trade_date"] == pd.Timestamp("2026-07-17")


def test_refresh_archives_an_interrupted_attempt_before_retry(tmp_path: Path) -> None:
    output = tmp_path / "runs" / "trade_date=2026-07-17"
    output.mkdir(parents=True)
    (output / "manifest.json").write_text(json.dumps({
        "schema_version": "daily_refresh/1.1",
        "trade_date": "2026-07-17",
        "status": "RUNNING",
        "created_at": "2026-07-17T10:00:00+00:00",
    }), encoding="utf-8")

    result = DailyRefresh(tmp_path, FakeTushare(), output_root=tmp_path / "runs").run("2026-07-17")

    assert result.status == "DATA_READY"
    attempts = list((output / "attempts").glob("interrupted_*.json"))
    assert len(attempts) == 1
    assert json.loads(attempts[0].read_text(encoding="utf-8"))["status"] == "INTERRUPTED"


def test_refresh_blocks_and_does_not_publish_if_one_source_is_bad(tmp_path: Path) -> None:
    class Broken(FakeTushare):
        def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
            frame = super().fetch(dataset_id, trade_date)
            return frame.iloc[0:0] if dataset_id == "moneyflow" else frame
    result = DailyRefresh(tmp_path, Broken()).run("2026-07-17")
    assert result.status == "DATA_BLOCKED"
    assert (result.output_dir / "manifest.json").exists()
    assert not (tmp_path / "data" / "daily_refresh" / "stock_daily" / "trade_date=2026-07-17.parquet").exists()
    assert result.source_status.loc[result.source_status.dataset_id.eq("moneyflow"), "status"].iloc[0] == "BLOCK"


def test_lhb_failure_degrades_only_its_sleeve_and_does_not_publish_fake_receipt(tmp_path: Path) -> None:
    class BrokenLhb(FakeTushare):
        def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
            if dataset_id == "lhb_detail_summary":
                raise ConnectionError("vendor unavailable")
            return super().fetch(dataset_id, trade_date)

    result = DailyRefresh(tmp_path, BrokenLhb()).run("2026-07-17")

    assert result.status == "DATA_READY"
    lhb = result.source_status.loc[result.source_status.dataset_id.eq("lhb_detail_summary")].iloc[0]
    assert (lhb.status, lhb.reason, bool(lhb.published)) == ("BLOCK", "fetch_error:ConnectionError", False)
    assert (tmp_path / "data" / "daily_refresh" / "stock_daily" / "trade_date=2026-07-17.parquet").exists()
    assert not (tmp_path / "data" / "daily_refresh" / "lhb_detail_summary" / "trade_date=2026-07-17.parquet").exists()
    receipts = json.loads((tmp_path / "data" / "source_publish_times.json").read_text(encoding="utf-8"))
    assert "lhb_detail_summary" not in receipts


def test_calendar_fallback_blocks_without_a_confirmed_future_session(tmp_path: Path) -> None:
    class NoCalendar(FakeTushare):
        def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
            return pd.DataFrame() if dataset_id == "trade_calendar" else super().fetch(dataset_id, trade_date)
    result = DailyRefresh(tmp_path, NoCalendar()).run("2026-07-17")
    calendar = result.source_status[result.source_status.dataset_id.eq("trade_calendar")].iloc[0]
    assert result.status == "DATA_BLOCKED"
    assert calendar.status == "BLOCK"
    assert calendar.reason == "future_open_session_missing"


def test_tushare_calendar_fetch_includes_a_future_scheduling_horizon() -> None:
    class Pro:
        kwargs = None

        def trade_cal(self, **kwargs):
            self.kwargs = kwargs
            return pd.DataFrame()

    pro = Pro()
    TushareDailySource(pro).fetch("trade_calendar", "2026-07-29")

    assert pro.kwargs == {
        "exchange": "SSE", "start_date": "20260729", "end_date": "20260819",
    }


def test_tushare_calendar_schema_normalizes_without_duplicate_trade_date() -> None:
    raw = pd.DataFrame({
        "exchange": ["SSE", "SSE"],
        "cal_date": ["20260729", "20260730"],
        "is_open": [1, 1],
        "pretrade_date": ["20260728", "20260729"],
    })

    result = normalize("trade_calendar", raw)

    assert result.columns.tolist().count("trade_date") == 1
    assert result.trade_date.tolist() == [pd.Timestamp("2026-07-29"), pd.Timestamp("2026-07-30")]


def test_calendar_validation_requires_current_and_future_open_sessions() -> None:
    current_only = pd.DataFrame({
        "exchange": ["SSE"], "trade_date": [pd.Timestamp("2026-07-29")], "is_open": [1],
    })
    with_future = pd.concat([
        current_only,
        pd.DataFrame({
            "exchange": ["SSE"], "trade_date": [pd.Timestamp("2026-07-30")], "is_open": [1],
        }),
    ], ignore_index=True)

    assert validate("trade_calendar", current_only, "2026-07-29").reason == "future_open_session_missing"
    assert validate("trade_calendar", with_future, "2026-07-29").status == "PASS"


def test_extended_release_publishes_pcr_and_project_owned_e5c_artifact(tmp_path: Path) -> None:
    class Extended(FakeTushare):
        def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
            if dataset_id == "option_pcr":
                return pd.DataFrame({"trade_date": [pd.Timestamp(trade_date)], "option_symbol": ["510300"], "pcr_volume": [0.9]})
            return super().fetch(dataset_id, trade_date)
    source = RoutedSource({
        "trade_calendar": Extended(), "stock_daily": Extended(), "stk_limit": Extended(),
        "daily_basic": Extended(), "moneyflow": Extended(), "benchmark_csi1000": Extended(),
        "option_pcr": Extended(), "e5c_factor_cache": EmbeddedE5CFactorSource(tmp_path),
    })
    result = DailyRefresh(tmp_path, source).run(
        "2026-07-17", datasets=("trade_calendar", "stock_daily", "stk_limit", "daily_basic", "moneyflow", "benchmark_csi1000", "option_pcr", "e5c_factor_cache"), publish=True,
    )
    assert result.status == "DATA_READY"
    assert (tmp_path / "data" / "cross_asset" / "option_pcr.parquet").exists()
    assert (tmp_path / "data" / "factor_cache" / "e5c_embedded_v2" / "2026" / "2026-07-17" / "factors.parquet").exists()
    assert result.source_status.status.eq("PASS").all()


def test_extended_release_publishes_industry_membership_overlay(tmp_path: Path) -> None:
    class Extended(FakeTushare):
        def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
            if dataset_id == "industry_pit":
                return pd.DataFrame({
                    "ts_code": ["600000.SH"], "trade_date": [pd.Timestamp(trade_date)],
                    "l1_name": ["金融"], "l2_name": ["银行"],
                })
            return super().fetch(dataset_id, trade_date)
    result = DailyRefresh(tmp_path, Extended()).run("2026-07-17", datasets=("industry_pit",))
    assert result.status == "DATA_READY"
    assert (tmp_path / "data" / "daily_refresh" / "industry_pit" / "trade_date=2026-07-17.parquet").exists()


def test_lhb_refresh_preserves_distinct_same_stock_events_and_provider_uses_overlay(tmp_path: Path) -> None:
    result = DailyRefresh(tmp_path, FakeTushare()).run(
        "2026-07-17", datasets=("lhb_detail_summary",), publish=True,
    )
    assert result.status == "DATA_READY"
    path = tmp_path / "data" / "daily_refresh" / "lhb_detail_summary" / "trade_date=2026-07-17.parquet"
    cached = pd.read_parquet(path)
    assert len(cached) == 2
    assert cached["event_id"].nunique() == 2
    provider = LocalTushareProvider(tmp_path)
    events = provider.read("lhb_detail_summary", DataRequest.build(start="2026-07-17", end="2026-07-17"))
    assert len(events) == 2
    assert events["reason_text"].nunique() == 2
    assert provider.publication_receipt("lhb_detail_summary")["trade_date"] == "2026-07-17"


def test_lhb_refresh_drops_exact_duplicate_events_but_keeps_distinct_reasons(tmp_path: Path) -> None:
    class DuplicateLhb(FakeTushare):
        def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
            frame = super().fetch(dataset_id, trade_date)
            if dataset_id == "lhb_detail_summary":
                return pd.concat([frame, frame.iloc[[0]]], ignore_index=True)
            return frame

    DailyRefresh(tmp_path, DuplicateLhb()).run("2026-07-17", datasets=("lhb_detail_summary",), publish=True)
    path = tmp_path / "data" / "daily_refresh" / "lhb_detail_summary" / "trade_date=2026-07-17.parquet"
    cached = pd.read_parquet(path)
    assert len(cached) == 2
    assert cached["event_id"].nunique() == 2
    assert cached["source_download_batch"].notna().all()
    assert cached["source_attempt_id"].notna().all()
    assert cached["source_payload_sha256"].notna().all()


def test_receipt_ledger_preserves_backfill_evidence_for_each_trade_date(tmp_path: Path) -> None:
    refresh = DailyRefresh(tmp_path, FakeTushare())
    refresh.run("2026-07-17", datasets=("lhb_detail_summary",), publish=True)
    refresh.run("2026-07-18", datasets=("lhb_detail_summary",), publish=True)
    payload = json.loads((tmp_path / "data" / "source_publish_times.json").read_text(encoding="utf-8"))
    assert receipt_for(payload, "lhb_detail_summary", "2026-07-17")["trade_date"] == "2026-07-17"
    assert receipt_for(payload, "lhb_detail_summary", "2026-07-18")["trade_date"] == "2026-07-18"


def test_lhb_confirmed_empty_response_keeps_release_ready_and_records_receipt(tmp_path: Path) -> None:
    class QuietLhb(FakeTushare):
        def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
            if dataset_id == "lhb_detail_summary":
                return pd.DataFrame()
            return super().fetch(dataset_id, trade_date)

    # Seed both a legacy row and a non-empty same-day overlay.  The confirmed
    # empty retry must suppress both instead of leaking a ghost signal.
    legacy_dir = tmp_path / "data" / "tushare" / "lhb_detail"
    legacy_dir.mkdir(parents=True)
    FakeTushare().fetch("lhb_detail_summary", "2026-07-17").to_parquet(
        legacy_dir / "lhb_detail_2026.parquet", index=False,
    )
    DailyRefresh(tmp_path, FakeTushare()).run(
        "2026-07-17", datasets=("lhb_detail_summary",), publish=True,
    )

    result = DailyRefresh(tmp_path, QuietLhb()).run(
        "2026-07-17", datasets=("lhb_detail_summary",), publish=True,
    )
    assert result.status == "DATA_READY"
    row = result.source_status.iloc[0]
    assert (row.status, row.reason) == ("WARN", "confirmed_no_event_rows")
    receipt = json.loads((tmp_path / "data" / "source_publish_times.json").read_text(encoding="utf-8"))
    assert receipt_for(receipt, "lhb_detail_summary", "2026-07-17")["trade_date"] == "2026-07-17"
    overlay = tmp_path / "data" / "daily_refresh" / "lhb_detail_summary" / "trade_date=2026-07-17.parquet"
    assert overlay.exists()
    assert pd.read_parquet(overlay).empty
    provider = LocalTushareProvider(tmp_path)
    events = provider.read("lhb_detail_summary", DataRequest.build(start="2026-07-17", end="2026-07-17"))
    assert events.empty


def test_lhb_alert_transitions_from_open_to_recovered(tmp_path: Path, monkeypatch) -> None:
    release = tmp_path / "release"
    release.mkdir()
    alert_dir = tmp_path / "alerts"
    monkeypatch.setenv("SAA_ALERT_DIR", str(alert_dir))
    status_path = release / "source_status.csv"
    pd.DataFrame([{
        "dataset_id": "lhb_detail_summary", "status": "WARN",
        "reason": "event_source_unconfirmed_or_stale", "row_count": 0,
    }]).to_csv(status_path, index=False)

    _record_lhb_alert(release, "2026-07-17")
    alert_path = alert_dir / "lhb_data_20260717.json"
    assert json.loads(alert_path.read_text(encoding="utf-8"))["status"] == "OPEN"

    pd.DataFrame([{
        "dataset_id": "lhb_detail_summary", "status": "PASS",
        "reason": "current_trade_date_present", "row_count": 12,
    }]).to_csv(status_path, index=False)
    _record_lhb_alert(release, "2026-07-17")
    assert json.loads(alert_path.read_text(encoding="utf-8"))["status"] == "RECOVERED"


def test_local_provider_prefers_a_daily_overlay_over_a_legacy_stock_file(tmp_path: Path) -> None:
    legacy = tmp_path / "data" / "stocks"
    legacy.mkdir(parents=True)
    pd.DataFrame({"stock_code": ["sh.600000"], "trade_date": [pd.Timestamp("2026-07-17")],
                  "open": [10.0], "high": [10.0], "low": [10.0], "close": [10.0],
                  "volume": [1.0], "amount": [1.0]}).to_parquet(legacy / "sh_600000.parquet", index=False)
    overlay = tmp_path / "data" / "daily_refresh" / "stock_daily"
    overlay.mkdir(parents=True)
    pd.DataFrame({"stock_code": ["sh.600000"], "trade_date": [pd.Timestamp("2026-07-17")],
                  "open": [11.0], "high": [11.0], "low": [11.0], "close": [11.0],
                  "volume": [1.0], "amount": [1.0]}).to_parquet(overlay / "trade_date=2026-07-17.parquet", index=False)
    provider = LocalTushareProvider(tmp_path)
    result = provider.read("stock_daily", DataRequest.build(start="2026-07-17", end="2026-07-17"))
    assert len(result) == 1
    assert result.iloc[0].close == 11.0


def test_publish_merge_normalizes_legacy_string_dates() -> None:
    merged = _merge(
        pd.DataFrame({"trade_date": ["2026-07-16"], "close": [1.0]}),
        pd.DataFrame({"trade_date": [pd.Timestamp("2026-07-17")], "close": [2.0]}),
        ["trade_date"],
    )
    assert len(merged) == 2
    assert pd.api.types.is_datetime64_any_dtype(merged["trade_date"])


def test_prepared_publication_is_invisible_until_commit(tmp_path: Path) -> None:
    incoming = pd.DataFrame({
        "stock_code": ["sh.600000"], "trade_date": [pd.Timestamp("2026-07-17")],
        "open": [10.0], "high": [10.0], "low": [9.0], "close": [10.0],
        "volume": [1.0], "amount": [1.0], "pct_change": [0.0], "vwap": [1.0],
    })
    stage = tmp_path / "data" / ".staging" / "publish"
    publish_dataset(tmp_path / "data", "stock_daily", incoming, stage_root=stage)
    target = tmp_path / "data" / "daily_refresh" / "stock_daily" / "trade_date=2026-07-17.parquet"
    assert not target.exists()
    commit_staged_publications(tmp_path / "data", stage)
    assert target.exists()
