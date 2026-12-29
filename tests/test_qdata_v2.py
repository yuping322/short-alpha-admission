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
        "index_daily": pd.DataFrame({
            "index_code": ["000852.SH", "000852.SH", "000905.SH"],
            "date": [*dates, dates[1]], "close": [100.0, 105.0, 800.0],
        }),
        "index_weight": pd.DataFrame({
            **keys, "index_code": "000300.SH", "weight": 100.0,
        }),
        "option_stats": pd.DataFrame({
            "date": [dates[0]] * 3, "underlying_code": ["A","B","C"],
            "call_volume": [20.0,10.0,0.0], "put_volume": [40.0,10.0,2.0],
            "pcr_volume": [2.0,1.0,None],
        }),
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
        "daily_basic": pd.DataFrame({
            **keys, "turnover_rate_f": [0.025, None], "turnover_rate": 0.01,
            "circ_mv": 25.0, "pb": 1.2,
        }),
        "money_flow": pd.DataFrame({
            **keys, "net_inflow": [-20000.0, 1234.0], "net_mf_volume_shares": [-1000.0, 100.0],
        }),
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


def test_canonical_units_on_pinned_snapshot(lake, monkeypatch):
    from short_alpha_admission_extensions.data_sources.qdata_provider import DataRequest, QDataProvider

    root, sid = lake
    reader = QDataProvider(root, qdata_root=root, fallback_to_local_tushare=False)
    request = DataRequest(start="2026-12-24", end="2026-12-25")
    basic = reader.read("daily_basic", request).sort_values("trade_date")
    assert basic.turnover_rate_f_pct.iloc[0] == 2.5
    assert pd.isna(basic.turnover_rate_f_pct.iloc[1])
    assert basic.circ_mv_cny.tolist() == [250000.0, 250000.0]
    flows = reader.read("moneyflow", request).sort_values("trade_date")
    assert flows.net_mf_amount_cny.tolist() == [-20000.0, 1234.0]
    assert flows.net_mf_volume_shares.tolist() == [-1000.0, 100.0]
    pd.testing.assert_frame_equal(basic, reader.read("daily_basic", request).sort_values("trade_date"))
    assert reader.snapshot()["qdata_snapshot_id"] == sid


def test_legacy_valuation_does_not_impute_free_float(tmp_path, monkeypatch):
    from short_alpha_admission_extensions.data_sources.qdata_provider import (
        DataContractError, DataRequest, QDataProvider,
    )

    monkeypatch.delenv("QDATA_SNAPSHOT_ID", raising=False)
    folder = tmp_path / "market_data" / "daily" / "stock_valuation"
    folder.mkdir(parents=True)
    frame = pd.DataFrame({
        "symbol": ["000001.SZ"], "date": ["2026-12-24"], "pb_ratio": [1.0],
        "turnover_rate": [8.0], "circulating_market_cap": [87000.0],
    })
    frame.to_parquet(folder / "2026.parquet")
    request = DataRequest(start="2026-12-24", end="2026-12-24")
    reader = QDataProvider(
        tmp_path, qdata_root=tmp_path, fallback_to_local_tushare=False, legacy_valuation_cap_unit="CNY"
    )
    with pytest.raises(DataContractError, match="turnover_rate_f_pct"):
        reader.read("daily_basic", request)
    frame.assign(turnover_rate_f=2.5).to_parquet(folder / "2026.parquet")
    result = reader.read("daily_basic", request)
    assert result.turnover_rate_f_pct.tolist() == [2.5]
    assert result.circ_mv_cny.tolist() == [87000.0]


def test_qdata_benchmark_prior_weights_and_pcr(lake):
    from short_alpha_admission_extensions.data_sources.qdata_provider import DataRequest, QDataProvider

    root, sid = lake
    reader = QDataProvider(root, qdata_root=root, fallback_to_local_tushare=False)
    day = DataRequest(start="2026-12-25", end="2026-12-25")
    prices = reader.read("benchmark_csi1000", day)
    assert prices.daily_return.tolist() == pytest.approx([0.05])
    assert prices.close.tolist() == [105.0]
    pool = reader.universe_history("csi300", "2026-12-25", "2026-12-25")
    assert pool.snapshot_date.dt.day.tolist() == [24, 25]
    pcr = reader.read("option_pcr", DataRequest(end="2026-12-24"))
    assert pcr.pcr_volume.tolist() == [1.5]
    assert pcr.pcr_underlying_count.tolist() == [2]
    assert reader.snapshot()["qdata_snapshot_id"] == sid


@pytest.mark.parametrize("bad", ["ratio", "duplicate", "negative"])
def test_invalid_option_stats_never_used(tmp_path, bad):
    from short_alpha_admission_extensions.data_sources.qdata_provider import (
        DataContractError, DataRequest, QDataProvider,
    )
    path = tmp_path / "market_data" / "daily" / "option_stats"
    path.mkdir(parents=True)
    frame = pd.DataFrame({
        "date": ["2026-12-24"], "underlying_code": ["A"],
        "call_volume": [10.0], "put_volume": [-10 if bad == "negative" else 10],
        "pcr_volume": [2.0 if bad == "ratio" else 1.0],
    })
    if bad == "duplicate":
        frame = pd.concat([frame, frame], ignore_index=True)
    frame.to_parquet(path / "2026.parquet")
    reader = QDataProvider(tmp_path, qdata_root=tmp_path)
    with pytest.raises(DataContractError, match="option_pcr"):
        reader.read("option_pcr", DataRequest(end="2026-12-24"))
