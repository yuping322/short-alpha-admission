from __future__ import annotations

from pathlib import Path
import json
from types import SimpleNamespace
import sys

import pandas as pd
import pytest

from short_alpha_admission.refresh.orchestrator import DailyRefresh
from short_alpha_admission_extensions.data_sources.refresh_normalize import normalize
from short_alpha_admission.refresh.sources import RoutedSource
from short_alpha_admission_extensions.data_sources.refresh_sources import (
    AksharePCRSource,
    TushareDailySource,
)
from short_alpha_admission_extensions.data_sources.refresh_validate import validate
from short_alpha_admission.refresh.publish import commit_staged_publications
from short_alpha_admission_extensions.data_sources.refresh_publish import _merge, publish_dataset
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission_extensions.data_sources.local_tushare import LocalTushareProvider
from short_alpha_admission.refresh.receipts import receipt_for
from short_alpha_admission_extensions.commands.data_refresh import (
    _completed_open_dates,
    _missing_receipt_dates,
    _profile_slow_pit_datasets,
    _refresh_missing_namechange,
    _refresh_stock_basic,
    _record_lhb_alert,
    _raw_receipt_is_current,
    refresh_fina_indicator,
    _stock_codes_for_refresh_dates,
)
from short_alpha_admission.plugins.configs import run_config


def test_backfill_completed_dates_excludes_same_day_before_after_close(tmp_path: Path) -> None:
    calendar = tmp_path / "tushare" / "trade_cal"
    calendar.mkdir(parents=True)
    pd.DataFrame({
        "trade_date": pd.to_datetime(["2026-08-11", "2026-08-12", "2026-08-13"]),
        "is_open": [1, 1, 1],
    }).to_parquet(calendar / "all.parquet", index=False)

    dates = _completed_open_dates(
        tmp_path, "2026-08-13", now=pd.Timestamp("2026-08-13 11:30", tz="Asia/Shanghai"),
    )

    assert dates == ["2026-08-11", "2026-08-12"]


def test_backfill_missing_dates_requires_every_selected_receipt(tmp_path: Path) -> None:
    ledger = {
        "schema_version": "source_receipts/2.0",
        "datasets": {
            "stock_daily": {"latest": {"trade_date": "2026-08-12", "status": "PASS"}, "by_trade_date": {
                "2026-08-11": [{"trade_date": "2026-08-11", "status": "PASS"}],
                "2026-08-12": [{"trade_date": "2026-08-12", "status": "PASS"}],
            }},
            "daily_basic": {"latest": {"trade_date": "2026-08-11", "status": "PASS"}, "by_trade_date": {
                "2026-08-11": [{"trade_date": "2026-08-11", "status": "PASS"}],
            }},
        },
    }
    (tmp_path / "source_publish_times.json").write_text(json.dumps(ledger), encoding="utf-8")

    missing = _missing_receipt_dates(
        tmp_path, ["2026-08-11", "2026-08-12"], ("stock_daily", "daily_basic"),
    )

    assert missing == ["2026-08-12"]


def test_backfill_does_not_rebuild_dates_before_receipt_ledger_cutover(tmp_path: Path) -> None:
    ledger = {
        "schema_version": "source_receipts/2.0",
        "datasets": {
            "stock_daily": {
                "latest": {"trade_date": "2026-08-07", "status": "PASS"},
                "by_trade_date": {"2026-08-07": [{"trade_date": "2026-08-07", "status": "PASS"}]},
            },
        },
    }
    (tmp_path / "source_publish_times.json").write_text(json.dumps(ledger), encoding="utf-8")

    missing = _missing_receipt_dates(
        tmp_path, ["2000-01-04", "2026-08-07", "2026-08-10"], ("stock_daily",),
    )

    assert missing == ["2026-08-10"]


def test_backfill_detects_a_hole_behind_latest_receipt(tmp_path: Path) -> None:
    ledger = {
        "schema_version": "source_receipts/2.0",
        "datasets": {
            "stock_daily": {
                "latest": {"trade_date": "2026-08-12", "status": "PASS"},
                "by_trade_date": {
                    "2026-08-10": [{"trade_date": "2026-08-10", "status": "PASS"}],
                    "2026-08-12": [{"trade_date": "2026-08-12", "status": "PASS"}],
                },
            },
            "daily_basic": {
                "latest": {"trade_date": "2026-08-12", "status": "PASS"},
                "by_trade_date": {
                    "2026-08-10": [{"trade_date": "2026-08-10", "status": "PASS"}],
                    "2026-08-11": [{"trade_date": "2026-08-11", "status": "PASS"}],
                    "2026-08-12": [{"trade_date": "2026-08-12", "status": "PASS"}],
                },
            },
        },
    }
    (tmp_path / "source_publish_times.json").write_text(json.dumps(ledger), encoding="utf-8")

    assert _missing_receipt_dates(
        tmp_path,
        ["2026-08-10", "2026-08-11", "2026-08-12"],
        ("stock_daily", "daily_basic"),
    ) == ["2026-08-11"]


def test_backfill_uses_global_ledger_cutover_for_a_selected_late_dataset(tmp_path: Path) -> None:
    ledger = {
        "schema_version": "source_receipts/2.0",
        "datasets": {
            "stock_daily": {"by_trade_date": {
                "2026-08-10": [{"trade_date": "2026-08-10", "status": "PASS"}],
            }},
            "industry_pit": {"by_trade_date": {
                "2026-08-12": [{"trade_date": "2026-08-12", "status": "PASS"}],
            }},
        },
    }
    (tmp_path / "source_publish_times.json").write_text(json.dumps(ledger), encoding="utf-8")

    assert _missing_receipt_dates(
        tmp_path, ["2026-08-10", "2026-08-11", "2026-08-12"], ("industry_pit",),
    ) == ["2026-08-10", "2026-08-11"]


def test_backfill_empty_ledger_requires_an_explicit_bootstrap_boundary(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="backfill receipt ledger is empty"):
        _missing_receipt_dates(tmp_path, ["2000-01-04", "2026-08-12"], ("stock_daily",))

    assert _missing_receipt_dates(
        tmp_path, ["2000-01-04", "2026-08-12"], ("stock_daily",),
        backfill_start="2026-08-12",
    ) == ["2026-08-12"]


def test_unified_profile_declares_both_slow_pit_refreshes() -> None:
    project = Path(__file__).resolve().parents[1]
    profile = run_config("unified_portfolio_v1", project_root=project)

    assert _profile_slow_pit_datasets(project, profile) == {"gdhs_daily", "fina_indicator"}


def test_refresh_stock_basic_and_missing_namechange_cover_new_listing(tmp_path: Path) -> None:
    class Pro:
        def stock_basic(self, **kwargs):
            if kwargs["list_status"] != "L":
                return pd.DataFrame()
            return pd.DataFrame({
                "ts_code": ["301707.SZ"], "name": ["新股"], "list_status": ["L"],
                "list_date": ["20260810"],
            })

        def namechange(self, **_kwargs):
            return pd.DataFrame({
                "ts_code": ["301707.SZ"], "name": ["新股"],
                "start_date": ["20260810"], "end_date": [None],
                "ann_date": ["20260810"],
            })

    daily = tmp_path / "daily_refresh" / "stock_daily"
    daily.mkdir(parents=True)
    pd.DataFrame({"stock_code": ["sz.301707"]}).to_parquet(
        daily / "trade_date=2026-08-10.parquet", index=False,
    )

    master = _refresh_stock_basic(Pro(), tmp_path)
    codes = _stock_codes_for_refresh_dates(tmp_path, ["2026-08-10"], master)
    repaired = _refresh_missing_namechange(Pro(), tmp_path, codes)

    assert master["stock_code"].tolist() == ["sz.301707"]
    assert repaired == 1
    history = tmp_path / "tushare" / "namechange" / "sz_301707.parquet"
    assert history.is_file()
    assert pd.read_parquet(history).loc[0, "stock_code"] == "sz.301707"


def test_missing_namechange_is_fail_closed(tmp_path: Path) -> None:
    class Pro:
        def namechange(self, **_kwargs):
            return pd.DataFrame()

    with pytest.raises(RuntimeError, match="sz.301707:empty_response"):
        _refresh_missing_namechange(Pro(), tmp_path, ["sz.301707"])


def test_namechange_missing_vendor_ann_date_uses_effective_start_date(tmp_path: Path) -> None:
    class Pro:
        def namechange(self, **_kwargs):
            return pd.DataFrame({
                "ts_code": ["689009.SH"], "name": ["九号公司-UWD"],
                "start_date": ["20201029"], "end_date": ["20210418"],
                "ann_date": [None],
            })

    assert _refresh_missing_namechange(Pro(), tmp_path, ["sh.689009"]) == 1
    frame = pd.read_parquet(tmp_path / "tushare" / "namechange" / "sh_689009.parquet")
    assert frame.loc[0, "ann_date"] == "20201029"
    assert bool(frame.loc[0, "ann_date_imputed"]) is True


def test_fina_indicator_refresh_is_atomic_and_records_observation(tmp_path: Path) -> None:
    master = tmp_path / "tushare" / "stock_basic"
    master.mkdir(parents=True)
    pd.DataFrame({
        "stock_code": ["sz.000001"], "list_date": ["19910403"], "delist_date": [None],
    }).to_parquet(master / "static.parquet", index=False)

    class Pro:
        def fina_indicator(self, **kwargs):
            assert kwargs["ts_code"] == "000001.SZ"
            return pd.DataFrame({
                "ts_code": ["000001.SZ"], "ann_date": ["20260430"],
                "end_date": ["20260331"], "roe_waa": [3.0],
            })

    payload = refresh_fina_indicator(
        Pro(), tmp_path, "2026-08-12", sleep_seconds=0,
    )

    path = tmp_path / "tushare" / "fina_indicator" / "sz_000001.parquet"
    assert payload["complete"] is True
    assert path.is_file()
    assert pd.read_parquet(path).loc[0, "stock_code"] == "sz.000001"
    assert _raw_receipt_is_current(
        tmp_path / "tushare" / "fina_indicator_refresh_receipt.json", "2026-08-12",
    )


def test_fina_indicator_refresh_does_not_promote_partial_batch(tmp_path: Path) -> None:
    master = tmp_path / "tushare" / "stock_basic"
    master.mkdir(parents=True)
    pd.DataFrame({
        "stock_code": ["sz.000001", "sz.000002"],
        "list_date": ["19910403", "19910403"], "delist_date": [None, None],
    }).to_parquet(master / "static.parquet", index=False)

    class Pro:
        def fina_indicator(self, **kwargs):
            if kwargs["ts_code"] == "000002.SZ":
                raise ConnectionError("offline")
            return pd.DataFrame({
                "ts_code": [kwargs["ts_code"]], "ann_date": ["20260430"],
                "end_date": ["20260331"],
            })

    with pytest.raises(RuntimeError, match="refresh failed"):
        refresh_fina_indicator(Pro(), tmp_path, "2026-08-12", sleep_seconds=0)

    assert not (tmp_path / "tushare" / "fina_indicator" / "sz_000001.parquet").exists()
    assert not (tmp_path / "tushare" / "fina_indicator_refresh_receipt.json").exists()


def test_fina_indicator_refresh_resumes_successful_staged_stocks(tmp_path: Path) -> None:
    master = tmp_path / "tushare" / "stock_basic"
    master.mkdir(parents=True)
    pd.DataFrame({
        "stock_code": ["sz.000001", "sz.000002"],
        "list_date": ["19910403", "19910403"], "delist_date": [None, None],
    }).to_parquet(master / "static.parquet", index=False)
    first_calls: list[str] = []

    class PartialPro:
        def fina_indicator(self, **kwargs):
            first_calls.append(kwargs["ts_code"])
            if kwargs["ts_code"] == "000002.SZ":
                raise ConnectionError("offline")
            return pd.DataFrame({
                "ts_code": [kwargs["ts_code"]], "ann_date": ["20260430"],
                "end_date": ["20260331"],
            })

    with pytest.raises(RuntimeError, match="refresh failed"):
        refresh_fina_indicator(PartialPro(), tmp_path, "2026-08-12", sleep_seconds=0)

    retry_calls: list[str] = []

    class RecoveredPro:
        def fina_indicator(self, **kwargs):
            retry_calls.append(kwargs["ts_code"])
            return pd.DataFrame({
                "ts_code": [kwargs["ts_code"]], "ann_date": ["20260430"],
                "end_date": ["20260331"],
            })

    payload = refresh_fina_indicator(
        RecoveredPro(), tmp_path, "2026-08-12", sleep_seconds=0,
    )

    assert first_calls.count("000001.SZ") == 1
    assert retry_calls == ["000002.SZ"]
    assert payload["resumed_stock_count"] == 1
    assert (tmp_path / "tushare" / "fina_indicator" / "sz_000001.parquet").is_file()
    assert (tmp_path / "tushare" / "fina_indicator" / "sz_000002.parquet").is_file()
    assert not any((tmp_path / "tushare" / ".fina_indicator_refresh").glob(
        "through_date=2026-08-12/request=*",
    ))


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
        if dataset_id == "option_pcr":
            return pd.DataFrame({
                "trade_date": [day],
                "option_symbol": ["SSE_ALL"],
                "pcr_volume": [0.9],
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


def test_akshare_pcr_schema_failure_is_not_hidden_by_another_vendor(monkeypatch) -> None:
    def broken_sse(**_kwargs):
        raise KeyError("SSE aggregate payload schema changed")

    monkeypatch.setitem(sys.modules, "akshare", SimpleNamespace(option_daily_stats_sse=broken_sse))
    with pytest.raises(KeyError, match="schema changed"):
        AksharePCRSource().fetch("option_pcr", "2026-07-21")


def test_pcr_empty_vendor_response_remains_empty(monkeypatch) -> None:
    monkeypatch.setitem(
        sys.modules,
        "akshare",
        SimpleNamespace(option_daily_stats_sse=lambda **_kwargs: pd.DataFrame()),
    )

    result = AksharePCRSource().fetch("option_pcr", "2026-07-21")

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


def test_refresh_publishes_to_explicit_nonstandard_data_root(tmp_path: Path) -> None:
    data_root = tmp_path / "shared" / "qsearch-data"

    result = DailyRefresh(
        tmp_path / "shared",
        FakeTushare(),
        output_root=tmp_path / "runs",
        data_root=data_root,
    ).run("2026-07-17")

    assert result.status == "DATA_READY"
    assert (
        data_root
        / "daily_refresh"
        / "stock_daily"
        / "trade_date=2026-07-17.parquet"
    ).exists()
    assert not (tmp_path / "shared" / "data" / "daily_refresh").exists()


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


def test_empty_calendar_blocks_without_deriving_it_from_stock_data(tmp_path: Path) -> None:
    class NoCalendar(FakeTushare):
        def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
            return pd.DataFrame() if dataset_id == "trade_calendar" else super().fetch(dataset_id, trade_date)
    result = DailyRefresh(tmp_path, NoCalendar()).run("2026-07-17")
    calendar = result.source_status[result.source_status.dataset_id.eq("trade_calendar")].iloc[0]
    assert result.status == "DATA_BLOCKED"
    assert calendar.status == "BLOCK"
    assert calendar.reason == "empty_source_response"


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


def test_extended_release_publishes_pcr(tmp_path: Path) -> None:
    class Extended(FakeTushare):
        def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
            if dataset_id == "option_pcr":
                return pd.DataFrame({"trade_date": [pd.Timestamp(trade_date)], "option_symbol": ["510300"], "pcr_volume": [0.9]})
            return super().fetch(dataset_id, trade_date)
    source = RoutedSource({
        "trade_calendar": Extended(), "stock_daily": Extended(), "stk_limit": Extended(),
        "daily_basic": Extended(), "moneyflow": Extended(), "benchmark_csi1000": Extended(),
        "option_pcr": Extended(),
    })
    result = DailyRefresh(tmp_path, source).run(
        "2026-07-17", datasets=("trade_calendar", "stock_daily", "stk_limit", "daily_basic", "moneyflow", "benchmark_csi1000", "option_pcr"), publish=True,
    )
    assert result.status == "DATA_READY"
    assert (tmp_path / "data" / "cross_asset" / "option_pcr.parquet").exists()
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

    # Seed both a base row and a non-empty same-day overlay. The confirmed
    # empty retry must suppress both instead of leaking a ghost signal.
    base_dir = tmp_path / "data" / "tushare" / "lhb_detail"
    base_dir.mkdir(parents=True)
    FakeTushare().fetch("lhb_detail_summary", "2026-07-17").to_parquet(
        base_dir / "lhb_detail_full.parquet", index=False,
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

    _record_lhb_alert(tmp_path, release, "2026-07-17")
    alert_path = alert_dir / "lhb_data_20260717.json"
    assert json.loads(alert_path.read_text(encoding="utf-8"))["status"] == "OPEN"

    pd.DataFrame([{
        "dataset_id": "lhb_detail_summary", "status": "PASS",
        "reason": "current_trade_date_present", "row_count": 12,
    }]).to_csv(status_path, index=False)
    _record_lhb_alert(tmp_path, release, "2026-07-17")
    assert json.loads(alert_path.read_text(encoding="utf-8"))["status"] == "RECOVERED"


def test_local_provider_prefers_a_daily_overlay_over_the_base_stock_panel(tmp_path: Path) -> None:
    base = tmp_path / "data" / "stocks"
    base.mkdir(parents=True)
    pd.DataFrame({"stock_code": ["sh.600000"], "trade_date": [pd.Timestamp("2026-07-17")],
                  "open": [10.0], "high": [10.0], "low": [10.0], "close": [10.0],
                  "volume": [1.0], "amount": [1.0]}).to_parquet(base / "stock_daily_full.parquet", index=False)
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


def test_lhb_refresh_filters_non_a_share_instruments() -> None:
    frame = pd.DataFrame({
        "上榜日": ["2026-07-31"] * 5,
        "代码": ["600000", "000001", "113707", "510300", "200016"],
        "龙虎榜净买额": [1.0] * 5,
        "上榜原因": ["test"] * 5,
    })

    result = normalize("lhb_detail_summary", frame)

    assert result["stock_code"].tolist() == ["sh.600000", "sz.000001"]


def test_token_supports_analysis_tushare_token_fallback(tmp_path: Path, monkeypatch) -> None:
    from short_alpha_admission_extensions.commands.data_refresh import _token

    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    monkeypatch.delenv("ANALYSIS_TUSHARE_TOKEN", raising=False)
    (tmp_path / ".env").write_text("# comment\nANALYSIS_TUSHARE_TOKEN=demo_tok_123\n", encoding="utf-8")
    assert _token(tmp_path) == "demo_tok_123"
    monkeypatch.setenv("TUSHARE_TOKEN", "primary_tok")
    assert _token(tmp_path) == "primary_tok"


def test_bulk_prefill_namechange_populates_missing_stocks(tmp_path: Path) -> None:
    from short_alpha_admission_extensions.commands.data_refresh import (
        _bulk_prefill_namechange,
        _valid_namechange_history,
    )

    class BulkPro:
        calls = 0

        def namechange(self, *, start_date=None, end_date=None, **_kwargs):
            self.calls += 1
            if start_date == "20240101":
                return pd.DataFrame({
                    "ts_code": ["000001.SZ", "600000.SH"],
                    "name": ["平安银行", "浦发银行"],
                    "start_date": ["20240102", "20240102"],
                    "end_date": [None, None],
                    "ann_date": ["20240102", "20240102"],
                })
            return pd.DataFrame()

    out_dir = tmp_path / "tushare" / "namechange"
    out_dir.mkdir(parents=True)
    pro = BulkPro()
    repaired = _bulk_prefill_namechange(pro, out_dir, ["sz.000001", "sh.600000"], through_year=2025)
    assert repaired == 2
    assert pro.calls < 20
    assert _valid_namechange_history(out_dir / "sz_000001.parquet")
    assert _valid_namechange_history(out_dir / "sh_600000.parquet")


def test_fina_indicator_refresh_uses_vip_bulk_fastpath(tmp_path: Path) -> None:
    master_dir = tmp_path / "tushare" / "stock_basic"
    master_dir.mkdir(parents=True)
    pd.DataFrame({
        "stock_code": ["sz.000001", "sh.600000"],
        "list_date": ["20100101", "20100101"],
        "delist_date": [None, None],
    }).to_parquet(master_dir / "static.parquet", index=False)

    class VipPro:
        vip_calls = 0
        per_stock_calls = 0

        def fina_indicator_vip(self, *, period, **_kwargs):
            self.vip_calls += 1
            if period == "20260630":
                return pd.DataFrame({
                    "ts_code": ["000001.SZ", "600000.SH"],
                    "ann_date": ["20260801", "20260802"],
                    "end_date": ["20260630", "20260630"],
                    "roe_waa": [11.2, 9.8],
                    "netprofit_yoy": [15.0, 22.5],
                    "ocf_to_profit": [1.1, 0.95],
                })
            return pd.DataFrame()

        def fina_indicator(self, **_kwargs):
            self.per_stock_calls += 1
            raise AssertionError("per-stock fina_indicator should not be called when VIP succeeds")

    pro = VipPro()
    payload = refresh_fina_indicator(pro, tmp_path, "2026-08-12", sleep_seconds=0)
    assert payload["status"] == "PASS"
    assert pro.vip_calls > 0
    assert pro.per_stock_calls == 0
    assert (tmp_path / "tushare" / "fina_indicator" / "sz_000001.parquet").is_file()
    assert (tmp_path / "tushare" / "fina_indicator" / "sh_600000.parquet").is_file()

