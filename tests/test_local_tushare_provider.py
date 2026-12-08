from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from short_alpha_admission.market_data import DataContractError, DataRequest
from short_alpha_admission_extensions.data_sources.local_tushare import LocalTushareProvider
from short_alpha_admission.market_data.contracts import contract_for
from short_alpha_admission.data import is_a_share_stock_code, normalize_stock_code


def _write_fixture(root: Path, *, duplicate_price: bool = False) -> None:
    (root / "data" / "stocks").mkdir(parents=True)
    (root / "data" / "tushare" / "daily_basic").mkdir(parents=True)
    (root / "data" / "tushare" / "moneyflow").mkdir(parents=True)
    (root / "data" / "tushare" / "stk_limit").mkdir(parents=True)
    (root / "data" / "tushare" / "stock_basic").mkdir(parents=True)
    (root / "data" / "tushare" / "trade_cal").mkdir(parents=True)
    (root / "data" / "benchmark").mkdir(parents=True)
    (root / "data" / "universe").mkdir(parents=True)
    dates = ["2025-01-02", "2025-01-03"]
    if duplicate_price:
        dates.append("2025-01-03")
    pd.DataFrame({
        "stock_code": ["sh.600000"] * len(dates), "trade_date": dates,
        "open": [100.0] * len(dates), "high": [102.0] * len(dates), "low": [99.0] * len(dates),
        "close": [101.0] * len(dates), "volume": [100.0] * len(dates), "amount": [1000.0] * len(dates),
        "vwap": [10.0] * len(dates), "pct_change": [1.0] * len(dates),
    }).to_parquet(root / "data" / "stocks" / "stock_daily_full.parquet", index=False)
    pd.DataFrame({
        "stock_code": ["sh.600000", "sh.600000"], "trade_date": dates[:2], "pb": [1.0, 1.1],
        "circ_mv": [100.0, 110.0], "turnover_rate_f": [2.5, 2.6],
    }).to_parquet(root / "data" / "tushare" / "daily_basic" / "all_daily_basic.parquet", index=False)
    pd.DataFrame({
        "stock_code": ["sh.600000", "sh.600000"], "trade_date": dates[:2],
        "net_mf_amount": [20.0, -10.0], "net_mf_vol": [30.0, -15.0],
    }).to_parquet(root / "data" / "tushare" / "moneyflow" / "moneyflow_full.parquet", index=False)
    pd.DataFrame({
        "stock_code": ["sh.600000", "sh.600000"], "trade_date": dates[:2],
        "up_limit": [111.0, 112.0], "down_limit": [91.0, 90.0],
    }).to_parquet(root / "data" / "tushare" / "stk_limit" / "stk_limit_full.parquet", index=False)
    pd.DataFrame({"stock_code": ["sh.600000"], "name": ["浦发银行"], "list_date": ["1999-11-10"]}).to_parquet(
        root / "data" / "tushare" / "stock_basic" / "static.parquet", index=False
    )
    pd.DataFrame({"exchange": ["SSE", "SSE"], "trade_date": dates[:2], "is_open": [1, 1]}).to_parquet(
        root / "data" / "tushare" / "trade_cal" / "all.parquet", index=False
    )
    pd.DataFrame({"trade_date": dates[:2], "close": [1000.0, 1010.0], "daily_return": [0.0, 0.01]}).to_parquet(
        root / "data" / "benchmark" / "benchmark_csi1000.parquet", index=False
    )
    (root / "data" / "universe" / "csi1000_2025-01.txt").write_text("600000.SH\n", encoding="utf-8")


def test_provider_normalizes_units_and_records_sources(tmp_path: Path) -> None:
    _write_fixture(tmp_path)
    provider = LocalTushareProvider(tmp_path)
    request = DataRequest.build("2025-01-02", "2025-01-03", ["600000.SH"])

    prices = provider.read("equity.daily_price", request)
    basic = provider.read("daily_basic", request)
    flow = provider.read("moneyflow", request)

    assert prices.loc[0, "volume_shares"] == 10_000.0
    assert prices.loc[0, "amount_cny"] == 1_000_000.0
    assert prices.loc[0, "vwap"] == 100.0
    assert basic.loc[0, "circ_mv_cny"] == 1_000_000.0
    assert basic.loc[0, "turnover_rate_f_pct"] == 2.5
    assert flow.loc[0, "net_mf_amount_cny"] == 200_000.0
    assert provider.universe("csi1000", "2025-01-15") == ["sh.600000"]
    known = provider.known_at(["stock_daily", "moneyflow"], prices["trade_date"])
    assert known.dt.hour.eq(20).all()
    snapshot = provider.snapshot()
    assert snapshot["provider_id"] == "local_tushare"
    assert snapshot["source_files"]
    assert snapshot["snapshot_sha256"]


def test_provider_never_uses_a_future_static_universe_snapshot(tmp_path: Path) -> None:
    _write_fixture(tmp_path)
    provider = LocalTushareProvider(tmp_path)

    with pytest.raises(DataContractError, match="no CSI1000 universe snapshot is available as of"):
        provider.universe("csi1000", "2024-12-31")


def test_provider_prefers_authoritative_pit_universe_over_static_snapshot(tmp_path: Path) -> None:
    _write_fixture(tmp_path)
    index_dir = tmp_path / "data" / "tushare" / "index_weight"
    index_dir.mkdir(parents=True)
    codes = ["sh.600000"] + [f"sz.{i:06d}" for i in range(1, 1000)]
    pd.DataFrame({
        "snapshot_date": [pd.Timestamp("2025-01-01")] * len(codes),
        "stock_code": codes,
        "weight": [0.1] * len(codes),
    }).to_parquet(index_dir / "csi1000_pit.parquet", index=False)

    provider = LocalTushareProvider(tmp_path)
    universe = provider.universe("csi1000", "2025-01-15")

    assert len(universe) == 1000
    assert "sh.600000" in universe
    read = [item for item in provider.snapshot()["reads"] if item["dataset_id"] == "universe_csi1000"][-1]
    assert not read["issues"]
    assert read["status"] == "PASS"
    assert read["date_min"] == "2025-01-01"


def test_fina_indicator_contract_uses_field_specific_units() -> None:
    units = contract_for("fina_indicator").unit_contract
    assert "roe_waa=percentage_points" in units
    assert "netprofit_yoy=percentage_points" in units
    assert "grossprofit_margin=percentage_points" in units
    assert "ocf_to_profit=dimensionless_ratio" in units


def test_provider_snapshot_reuses_unchanged_file_hashes(tmp_path: Path, monkeypatch) -> None:
    _write_fixture(tmp_path)
    provider = LocalTushareProvider(tmp_path)
    provider.read("stock_daily", DataRequest.build("2025-01-02", "2025-01-03", ["sh.600000"]))
    calls = []
    original = provider._sha256
    monkeypatch.setattr(provider, "_sha256", lambda path: calls.append(path) or original(path))
    first = provider.snapshot()
    second = provider.snapshot()
    assert first["source_files"] == second["source_files"]
    assert len(calls) == len(first["source_files"])


def test_provider_rejects_duplicate_canonical_primary_keys(tmp_path: Path) -> None:
    _write_fixture(tmp_path, duplicate_price=True)
    provider = LocalTushareProvider(tmp_path)
    with pytest.raises(DataContractError, match="duplicate rows"):
        provider.read("stock_daily", DataRequest.build("2025-01-02", "2025-01-03", ["sh.600000"]))


def test_industry_point_request_carries_last_known_membership_forward(tmp_path: Path) -> None:
    directory = tmp_path / "data" / "industry_pit"
    directory.mkdir(parents=True)
    pd.DataFrame({
        "trade_date": [pd.Timestamp("2026-07-13")], "stock_code": ["600000.SH"],
        "ts_code": ["600000.SH"], "industry": ["银行"], "l2_name": ["银行"],
    }).to_parquet(directory / "sw2021_membership_daily.parquet", index=False)
    provider = LocalTushareProvider(tmp_path)
    result = provider.read("industry_pit", DataRequest.build(
        "2026-07-17", "2026-07-17", ["sh.600000"],
    ))
    assert result.iloc[0].trade_date == pd.Timestamp("2026-07-17")
    assert result.iloc[0].industry_source_trade_date == pd.Timestamp("2026-07-13")


def test_industry_range_request_carries_last_known_membership_to_open_dates(tmp_path: Path) -> None:
    directory = tmp_path / "data" / "industry_pit"
    directory.mkdir(parents=True)
    pd.DataFrame({
        "trade_date": [pd.Timestamp("2026-07-13")], "stock_code": ["600000.SH"],
        "ts_code": ["600000.SH"], "industry": ["银行"], "l2_name": ["银行"],
    }).to_parquet(directory / "sw2021_membership_daily.parquet", index=False)
    calendar_dir = tmp_path / "data" / "tushare" / "trade_cal"
    calendar_dir.mkdir(parents=True)
    pd.DataFrame({
        "trade_date": pd.to_datetime(["2026-07-14", "2026-07-15", "2026-07-16"]),
        "is_open": [1, 0, 1],
    }).to_parquet(calendar_dir / "all.parquet", index=False)

    provider = LocalTushareProvider(tmp_path)
    result = provider.read("industry_pit", DataRequest.build(
        "2026-07-14", "2026-07-16", ["sh.600000"],
    ))

    assert result["trade_date"].tolist() == [
        pd.Timestamp("2026-07-14"), pd.Timestamp("2026-07-16"),
    ]
    assert result["industry_l2"].tolist() == ["银行", "银行"]


def test_industry_range_request_fills_gap_between_base_and_overlay(tmp_path: Path) -> None:
    directory = tmp_path / "data" / "industry_pit"
    directory.mkdir(parents=True)
    pd.DataFrame({
        "trade_date": [pd.Timestamp("2026-07-13")], "stock_code": ["600000.SH"],
        "ts_code": ["600000.SH"], "industry": ["银行"], "l2_name": ["银行"],
    }).to_parquet(directory / "sw2021_membership_daily.parquet", index=False)
    overlay = tmp_path / "data" / "daily_refresh" / "industry_pit"
    overlay.mkdir(parents=True)
    pd.DataFrame({
        "trade_date": [pd.Timestamp("2026-07-17")], "stock_code": ["sh.600000"],
        "industry_l2": ["股份制银行"],
    }).to_parquet(overlay / "trade_date=2026-07-17.parquet", index=False)
    calendar = tmp_path / "data" / "tushare" / "trade_cal"
    calendar.mkdir(parents=True)
    pd.DataFrame({
        "trade_date": pd.to_datetime(["2026-07-14", "2026-07-15", "2026-07-16", "2026-07-17"]),
        "is_open": [1, 1, 1, 1],
    }).to_parquet(calendar / "all.parquet", index=False)

    result = LocalTushareProvider(tmp_path).read(
        "industry_pit", DataRequest.build("2026-07-14", "2026-07-17", ["sh.600000"]),
    )

    assert result["trade_date"].tolist() == list(pd.bdate_range("2026-07-14", "2026-07-17"))
    assert result["industry_l2"].tolist() == ["银行", "银行", "银行", "股份制银行"]


def test_industry_range_request_fills_per_stock_membership_gap(tmp_path: Path) -> None:
    directory = tmp_path / "data" / "industry_pit"
    directory.mkdir(parents=True)
    pd.DataFrame({
        "trade_date": pd.to_datetime([
            "2026-07-13", "2026-07-14", "2026-07-15",
            "2026-07-13", "2026-07-15",
        ]),
        "stock_code": ["600000.SH", "600000.SH", "600000.SH", "000001.SZ", "000001.SZ"],
        "ts_code": ["600000.SH", "600000.SH", "600000.SH", "000001.SZ", "000001.SZ"],
        "industry": ["银行", "银行", "银行", "券商", "券商"],
        "l2_name": ["银行", "银行", "银行", "券商", "券商"],
    }).to_parquet(directory / "sw2021_membership_daily.parquet", index=False)
    calendar_dir = tmp_path / "data" / "tushare" / "trade_cal"
    calendar_dir.mkdir(parents=True)
    pd.DataFrame({
        "trade_date": pd.to_datetime(["2026-07-14", "2026-07-15", "2026-07-16"]),
        "is_open": [1, 1, 1],
    }).to_parquet(calendar_dir / "all.parquet", index=False)

    result = LocalTushareProvider(tmp_path).read(
        "industry_pit", DataRequest.build(
            "2026-07-14", "2026-07-16", ["sh.600000", "sz.000001"],
        ),
    )

    assert len(result) == 6
    assert result.loc[
        result["stock_code"].eq("sz.000001") & result["trade_date"].eq(pd.Timestamp("2026-07-14")),
        "industry_l2",
    ].tolist() == ["券商"]


def test_stk_limit_reads_the_canonical_aggregate(tmp_path: Path) -> None:
    _write_fixture(tmp_path)
    provider = LocalTushareProvider(tmp_path)
    result = provider.read("stk_limit", DataRequest.build("2025-01-02", "2025-01-03", ["sh.600000"]))
    assert len(result) == 2
    paths = provider.snapshot()["reads"][-1]["paths"]
    assert any(path.endswith("stk_limit_full.parquet") for path in paths)


def test_st_flags_coverage_check_finds_missing_universe_partition(tmp_path: Path) -> None:
    index_dir = tmp_path / "data" / "tushare" / "index_weight"
    history_dir = tmp_path / "data" / "tushare" / "namechange"
    index_dir.mkdir(parents=True)
    history_dir.mkdir(parents=True)
    pd.DataFrame({
        "snapshot_date": pd.to_datetime(["2026-05-29", "2026-05-29"]),
        "stock_code": ["sh.600000", "sh.688007"],
        "weight": [0.5, 0.5],
    }).to_parquet(index_dir / "csi1000_pit.parquet", index=False)
    pd.DataFrame({
        "name": ["浦发银行"], "start_date": ["19991110"], "end_date": [None],
    }).to_parquet(history_dir / "sh_600000.parquet", index=False)

    provider = LocalTushareProvider(tmp_path)
    issues = provider.source_coverage_issues(
        "st_flags_pit",
        "2026-06-18",
        "2026-08-07",
        {"coverage_universe": "csi1000", "coverage_lookback_calendar_days": 80},
    )

    assert "pit_namechange_missing:1" in issues
    assert "pit_namechange_missing_examples:sh.688007" in issues


def test_industry_point_request_prefers_a_published_daily_overlay(tmp_path: Path) -> None:
    directory = tmp_path / "data" / "industry_pit"
    directory.mkdir(parents=True)
    pd.DataFrame({
        "trade_date": [pd.Timestamp("2026-07-13")], "stock_code": ["600000.SH"],
        "ts_code": ["600000.SH"], "industry": ["银行"], "l2_name": ["银行"],
    }).to_parquet(directory / "sw2021_membership_daily.parquet", index=False)
    overlay = tmp_path / "data" / "daily_refresh" / "industry_pit"
    overlay.mkdir(parents=True)
    pd.DataFrame({
        "trade_date": [pd.Timestamp("2026-07-17")], "stock_code": ["sh.600000"],
        "industry_l2": ["股份制银行"],
    }).to_parquet(overlay / "trade_date=2026-07-17.parquet", index=False)
    provider = LocalTushareProvider(tmp_path)
    result = provider.read("industry_pit", DataRequest.build(
        "2026-07-17", "2026-07-17", ["sh.600000"],
    ))
    assert result.iloc[0].industry_l2 == "股份制银行"
    assert result.iloc[0].industry_source_trade_date == pd.Timestamp("2026-07-17")


def test_provider_records_missing_requested_symbol_file(tmp_path: Path) -> None:
    _write_fixture(tmp_path)
    provider = LocalTushareProvider(tmp_path, strict=True)
    frame = provider.read("moneyflow", DataRequest.build("2025-01-02", "2025-01-03", ["sh.600000", "sz.000001"]))
    assert len(frame) == 2
    issues = provider.snapshot()["reads"][-1]["issues"]
    assert "missing_symbol_files:1/2" in issues


def test_normalize_stock_code_canonicalizes_beijing_prefix() -> None:
    assert normalize_stock_code("sz.920000") == "bj.920000"
    assert normalize_stock_code("920000.BJ") == "bj.920000"


def test_a_share_classifier_rejects_other_exchange_instruments() -> None:
    assert is_a_share_stock_code("600000.SH")
    assert is_a_share_stock_code("sz.000001")
    assert is_a_share_stock_code("sz.302132")
    assert is_a_share_stock_code("920000.BJ")
    assert not is_a_share_stock_code("113707.SH")
    assert not is_a_share_stock_code("sh.510300")
    assert not is_a_share_stock_code("sz.200016")


def test_lhb_provider_filters_convertible_bonds_and_funds(tmp_path: Path) -> None:
    directory = tmp_path / "data" / "tushare" / "lhb_detail"
    directory.mkdir(parents=True)
    pd.DataFrame({
        "上榜日": ["2026-07-31"] * 4,
        "代码": ["600000", "000001", "113707", "510300"],
        "龙虎榜净买额": [1.0] * 4,
        "上榜原因": ["test", "test", "可转债上市首日", "ETF"]
    }).to_parquet(directory / "lhb_detail_full.parquet", index=False)

    result = LocalTushareProvider(tmp_path).read(
        "lhb_detail_summary", DataRequest.build("2026-07-31", "2026-07-31"),
    )

    assert result["stock_code"].tolist() == ["sh.600000", "sz.000001"]
