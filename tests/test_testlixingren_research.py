import json
from pathlib import Path
import subprocess
import sys

import numpy as np
import pandas as pd

from short_alpha_admission_extensions.research.testlixingren_overlays import entry_scores
from short_alpha_admission_extensions.strategies.rfscore7_pb10 import BASE_ID, STR_ID, salience_str
from short_alpha_admission.refresh.receipts import append_receipt
from short_alpha_admission_extensions.strategies.rfscore7_overlays import OVERLAY_IDS, SLOTS

ROOT = Path(__file__).resolve().parents[1]


def _parquet(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(data).to_parquet(path, index=False)


def test_all_six_rfscore_variants_run_native_admission(tmp_path, monkeypatch):
    data = tmp_path / "data"
    state = tmp_path / "state"
    monkeypatch.setenv("SAA_PROJECT_ROOT", str(ROOT))
    monkeypatch.setenv("SAA_DATA_ROOT", str(data))
    monkeypatch.setenv("SAA_STATE_ROOT", str(state))
    codes = [f"sh.{600000 + n}" for n in range(20)]
    dates = pd.bdate_range("2025-01-02", "2025-04-18")
    panel = pd.MultiIndex.from_product([codes, dates], names=["stock_code", "trade_date"]).to_frame(index=False)
    i = np.arange(len(panel))
    close = 15 + np.sin(i / 7) * .3 + np.sin(i / 13) * .2
    _parquet(data / "stocks/stock_daily_full.parquet", panel.assign(
        open=close, high=close + .1, low=close - .1, close=close,
        volume=100_000.0, amount=close * 10_000,
    ))
    _parquet(data / "tushare/daily_basic/all_daily_basic.parquet", panel.assign(
        pe=10., pb=panel.stock_code.map(dict(zip(codes, np.linspace(.8, 3., len(codes)), strict=True))),
        circ_mv=400_000., turnover_rate_f=1.,
    ))
    _parquet(data / "tushare/stk_limit/stk_limit_full.parquet",
             panel.assign(up_limit=18., down_limit=12., pre_close=close))
    _parquet(data / "tushare/stock_basic/static.parquet",
             {"stock_code": codes, "name": "样本", "list_date": "2000-01-01"})
    _parquet(data / "industry_pit/sw2021_membership_daily.parquet",
             panel.assign(industry_l2=panel.stock_code.str[-1:]))
    market_dates = pd.bdate_range("2022-03-01", dates[-1])
    _parquet(data / "tushare/trade_cal/all.parquet",
             {"exchange": "SSE", "trade_date": market_dates, "is_open": 1})
    idx = np.arange(len(market_dates), dtype=float)
    low_idx = 3000 + 2 * idx + 50 * np.sin(idx / 17)
    _parquet(data / "research/rfscore7_csi300.parquet", {
        "trade_date": market_dates, "low": low_idx, "high": low_idx + 30 + 9 * np.sin(idx / 7),
        "pe_ratio": 12 + np.cos(idx / 20),
    })
    _parquet(data / "research/rfscore7_pmi.parquet", {
        "pub_date": ["2025-02-27", "2025-03-10"], "pmi": [48., 51.],
    })
    for code, history in panel.assign(close=close).loc[lambda x: x.stock_code.isin(codes[:5])].groupby("stock_code"):
        bars = history.merge(pd.DataFrame({"slot": SLOTS}), how="cross")
        bar_end = pd.to_datetime(bars.trade_date.dt.strftime("%Y-%m-%d") + " " + bars.slot)
        price = bars.close + .01
        _parquet(data / f"research/rfscore7_minute_bars/{code}.parquet", {
            "bar_end": bar_end, "high": price + .01, "low": price - .01, "close": price,
            "amount_cny": price * 10_000, "volume_shares": 10_000,
        })
    _parquet(data / "benchmark/benchmark_csi1000.parquet",
             {"trade_date": dates, "close": 1000., "daily_return": .0001})
    for pool, members in (("csi300", codes[:10]), ("csi500", codes[10:]), ("csi1000", codes)):
        _parquet(data / f"tushare/index_weight/{pool}_pit.parquet",
                 {"stock_code": members, "snapshot_date": "2024-12-31", "weight": 10.})
    for code in codes:
        _parquet(data / f"tushare/namechange/{code.replace('.', '_')}.parquet",
                 [{"name": "样本", "start_date": "2000-01-01", "end_date": None, "ann_date": "2000-01-01"}])

    quarters = pd.period_range("2023Q3", "2024Q4", freq="Q").to_timestamp(how="end").normalize()
    reports = [
        {"stock_code": code, "stat_date": period, "pub_date": period + pd.Timedelta(days=30),
         "roa_pct": 1.0 + quarter * .1, "operating_cashflow_cny": 10.,
         "total_assets_cny": 100., "non_current_liabilities_cny": 20. - quarter,
         "gross_margin_pct": 20. + quarter, "revenue_cny": 25. + quarter}
        for code in codes for quarter, period in enumerate(quarters)
    ]
    reports.append(dict(reports[5], pub_date=pd.Timestamp("2025-03-05"), roa_pct=-1.))
    _parquet(data / "research/rfscore7_financials.parquet", reports)
    scanner_receipt = pd.Timestamp.now(tz="Asia/Shanghai").normalize() + pd.Timedelta(hours=22)
    (data / "source_publish_times.json").write_text(
        json.dumps(append_receipt({}, "daily_basic", {
            "published_at": scanner_receipt.isoformat(), "trade_date": "2025-04-18",
        })), encoding="utf-8",
    )

    result = subprocess.run(
        [sys.executable, "-m", "short_alpha_admission", "admission", "--profile", "rfscore7_pb10_all_research",
         "--run-id", "rf7_smoke", "--start", "2025-03-03", "--end", "2025-04-18"],
        capture_output=True, text=True,
    )
    run = state / "short_alpha_review/runs/rf7_smoke"
    assert (run / "manifest.json").exists(), result.stderr
    manifest = json.loads((run / "manifest.json").read_text())
    assert (manifest["preflight_status"], manifest["run_status"]) == ("READY", "SUCCEEDED"), manifest
    assert manifest["measurement_scope"] == "standalone_shadow_zero_portfolio"
    assert result.returncode == 4 and manifest["review_decision"] == "NO_DECISION"
    assert not manifest["errors"]
    for sid in (BASE_ID, STR_ID, *OVERLAY_IDS.values()):
        run_paths = list(run.glob(f"**/{sid}/standalone/*/signal_board.parquet"))
        assert len(run_paths) == 1
        signals = pd.read_parquet(run_paths[0])
        assert signals.target_weight.max() <= 1 / 15
        assert signals.groupby("signal_date").target_weight.sum().max() < 1
        subject = signals.loc[signals.stock_code.eq(codes[0])]
        if sid in {BASE_ID, STR_ID, OVERLAY_IDS["entry"]}:
            assert subject.signal_date.max() == pd.Timestamp("2025-03-05")
        assert (subject.pub_date < subject.signal_date).all()
        assert pd.read_parquet(run_paths[0].with_name("holdings.parquet")).shape[0] > 0
        if sid == STR_ID:
            assert signals.str_value.notna().all()
        elif sid == OVERLAY_IDS["pmi"]:
            assert signals.signal_date.min() == pd.Timestamp("2025-03-11")
        elif sid == OVERLAY_IDS["pe"]:
            assert np.allclose(signals.target_weight, signals.overlay_multiplier / 15)
            assert signals.overlay_multiplier.between(.05, .95).all()
        elif sid == OVERLAY_IDS["rsrs"]:
            assert signals.rsrs_score.ge(0).all()
        elif sid == OVERLAY_IDS["entry"]:
            execution = pd.read_parquet(run_paths[0].with_name("execution_board.parquet"))
            fills = execution.loc[execution.filled_shares.gt(0)]
            assert not fills.empty
            assert fills.filled_shares.le(200).all()
            assert fills.entry_bar_end.notna().all()
            triggered = fills.loc[fills.entry_trigger_bar_end.notna()]
            assert triggered.entry_trigger_bar_end.lt(triggered.entry_bar_end).all()
            np.testing.assert_allclose(fills.entry_price, fills.overlay_entry_price)


def test_overlay_commands_use_only_point_in_time_inputs(tmp_path):
    script = ROOT / "scripts/research_testlixingren_overlays.py"
    dates = pd.bdate_range("2022-01-03", periods=640)
    index = np.arange(len(dates), dtype=float)
    low = 100 + .2 * index + np.sin(index / 4)
    pd.DataFrame({"trade_date": dates, "low": low, "high": low + 12 + np.sin(index / 7),
                  "pe_ratio": 12 + np.cos(index / 12)}).to_csv(tmp_path / "index.csv", index=False)
    release = dates[-5]
    pd.DataFrame({"pub_date": [dates[-30], release], "pmi": [48, 51]}).to_csv(tmp_path / "pmi.csv", index=False)
    market_out = tmp_path / "market.csv"
    subprocess.run([sys.executable, str(script), "market", "--index", str(tmp_path / "index.csv"),
                    "--pmi", str(tmp_path / "pmi.csv"), "--out", str(market_out)], check=True)
    market = pd.read_csv(market_out, parse_dates=["trade_date"]).set_index("trade_date")
    assert market.loc[release, "pmi"] == 48
    assert market.loc[dates[-4], "pmi"] == 51
    assert pd.notna(market.iloc[-1].rsrs_score)
    assert pd.notna(market.iloc[-1].pe_equity_weight)

    timestamps = [
        *pd.date_range("2025-04-18 09:35", "2025-04-18 11:30", freq="5min"),
        *pd.date_range("2025-04-18 13:05", "2025-04-18 15:00", freq="5min"),
    ]
    price = np.linspace(10., 10.5, len(timestamps))
    code = "sh.600000"
    bars = pd.DataFrame({"bar_end": timestamps, "open": price, "high": price + .1, "low": price - .1,
                         "close": price, "volume_shares": 100_000, "amount_cny": price * 100_000})
    _parquet(tmp_path / f"bars/{code}.parquet", bars)
    _parquet(tmp_path / "limits/trade_date=2025-04-18.parquet",
             [{"stock_code": code, "trade_date": pd.Timestamp("2025-04-18"),
               "up_limit": 11., "down_limit": 9.}])
    pd.DataFrame([{"stock_code": code, "trade_date": "2025-04-18", "shares": 200}]).to_csv(
        tmp_path / "orders.csv", index=False,
    )
    entry_out = tmp_path / "entry.csv"
    subprocess.run([sys.executable, str(script), "entry", "--orders", str(tmp_path / "orders.csv"),
                    "--bars", str(tmp_path / "bars"), "--limits", str(tmp_path / "limits"),
                    "--out", str(entry_out), "--threshold", "0.2"], check=True)
    entries = pd.read_csv(entry_out)
    assert set(entries.scenario) == {"base", "stress"}
    assert entries.overlay_fill_rate.eq(1).all()
    assert entries.first_eligible_bar_end.gt(entries.trigger_bar_end).all()
    pd.testing.assert_series_equal(entry_scores(bars).iloc[:40], entry_scores(bars.iloc[:40]))


def test_salience_is_invariant_to_appended_returns():
    returns = pd.DataFrame({"a": [0., .05, .01, -.02, .03], "b": [.01, -.01, .02, .01, -.02]})
    scored = salience_str(returns, window=3)
    assert scored.iloc[2, 0] > 0
    pd.testing.assert_frame_equal(scored.iloc[:4], salience_str(returns.iloc[:4], window=3))
