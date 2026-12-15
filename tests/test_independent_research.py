from pathlib import Path
import json
import subprocess
import sys

import numpy as np
import pandas as pd

from short_alpha_admission_extensions.strategies.independent_research import FLUSH_ID, FUND_ID, STR_ID

ROOT = Path(__file__).resolve().parents[1]


def _write(data, name, payload):
    file = data / name
    file.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(payload).to_parquet(file, index=False)


def test_independent_candidates_run_through_shared_execution(tmp_path, monkeypatch):
    data = tmp_path / "data"
    state = tmp_path / "state"
    monkeypatch.setenv("SAA_PROJECT_ROOT", str(ROOT))
    monkeypatch.setenv("SAA_DATA_ROOT", str(data))
    monkeypatch.setenv("SAA_STATE_ROOT", str(state))
    codes = [f"sh.{600000 + i}" for i in range(40)]
    days = pd.bdate_range("2025-01-02", "2025-06-30")
    panel = pd.MultiIndex.from_product([codes, days], names=["stock_code", "trade_date"]).to_frame(index=False)
    returns = np.sin(np.arange(len(panel)) / 3) * .002 + .001
    opening = np.zeros(len(panel))
    event_date = pd.Timestamp("2025-05-21")
    event_code = codes[0]
    event = panel.stock_code.eq(event_code) & panel.trade_date.eq(event_date)
    previous_five = panel.stock_code.eq(event_code) & panel.trade_date.isin(days[days < event_date][-5:])
    returns[previous_five] = -.014
    returns[event] = .006
    opening[event] = -.05
    panel["close"] = 20 * pd.Series(1 + returns).groupby(panel.stock_code).cumprod()
    panel["pre_close"] = panel.close / (1 + returns)
    panel["open"] = panel.pre_close * (1 + opening)
    panel["high"] = panel[["close", "open"]].max(axis=1) + .02
    panel["low"] = panel[["close", "open"]].min(axis=1) - .02
    panel["amount"] = np.where(event, 220_000, 100_000)
    panel["volume"] = panel.amount * 10 / panel.close
    _write(data, "stocks/stock_daily_full.parquet", panel)
    _write(data, "tushare/stk_limit/stk_limit_full.parquet", panel.assign(
        up_limit=panel.pre_close * 1.1, down_limit=panel.pre_close * .9,
    ))
    _write(data, "tushare/trade_cal/all.parquet", {"trade_date": days, "exchange": "SSE", "is_open": 1})
    _write(data, "benchmark/benchmark_csi1000.parquet", {"trade_date": days, "close": 1000., "daily_return": .0001})
    _write(data, "industry_pit/sw2021_membership_daily.parquet", panel.assign(
        industry_l2=panel.stock_code.str[-1],
    ))
    for pool in ("csi500", "csi1000"):
        _write(data, f"tushare/index_weight/{pool}_pit.parquet", {
            "stock_code": codes, "weight": 2.5, "snapshot_date": "2024-12-31",
        })
    for code in codes:
        _write(data, f"tushare/namechange/{code.replace('.', '_')}.parquet", [
            {"name": "样本", "start_date": "2000-01-01", "end_date": None, "ann_date": "2000-01-01"},
        ])
        _write(data, f"tushare/fina_indicator/{code.replace('.', '_')}.parquet", [
            {"stock_code": code, "pub_date": "2024-10-25", "stat_date": "2024-09-30", "roe": 12.0, "roe_waa": 12.0, "netprofit_yoy": 15.0, "ocf_to_profit": 1.1},
            {"stock_code": code, "pub_date": "2025-04-25", "stat_date": "2025-03-31", "roe": 12.5, "roe_waa": 12.5, "netprofit_yoy": 18.0, "ocf_to_profit": 1.2},
        ])
    _write(data, "tushare/daily_basic/all_daily_basic.parquet", panel[["stock_code", "trade_date"]].assign(
        pe_ttm=15.0,
        pb=2.0,
        circ_mv=1_000_000.0,
        total_mv=1_200_000.0,
        turnover_rate_f=2.0,
    ))

    source = tmp_path / "raw_fund"
    roster = []
    for period, pub, ratio in (("2024-09-30", "20241021", .10), ("2025-03-31", "20250502", .15)):
        _write(source, f"date={period}/data.parquet", [
            {"fund_code": str(fund), "ann_date": pub, "symbol": code,
             "market_value": 10_000, "stk_float_ratio": ratio}
            for fund in range(3) for code in codes[:3]
        ])
        roster.extend({"fund_code": str(fund), "report_date": period, "fund_id": str(fund)} for fund in range(3))
    roster_path = tmp_path / "roster.csv"
    pd.DataFrame(roster).to_csv(roster_path, index=False)
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/prepare_fund_disclosures.py"), "--source", str(source),
         "--roster", str(roster_path), "--out", str(data / "research/fund_position_disclosures.parquet")],
        check=True,
    )

    result = subprocess.run(
        [sys.executable, "-m", "short_alpha_admission", "admission", "--profile", "independent_alpha_research",
         "--start", "2025-05-01", "--end", "2025-06-30", "--run-id", "independent_test",
         "--set", "admission.all_scenarios=true"], capture_output=True, text=True,
    )
    run = state / "short_alpha_review/runs/independent_test"
    assert (run / "manifest.json").exists(), result.stderr
    manifest = json.loads((run / "manifest.json").read_text())
    assert manifest["run_status"] == "SUCCEEDED"
    assert not manifest["errors"]
    assert manifest["measurement_scope"] == "standalone_shadow_zero_portfolio"
    for sid in (FUND_ID, STR_ID, FLUSH_ID):
        base = run / "strategies" / sid / "standalone"
        assert len(list(base.glob("*/signal_board.parquet"))) == 2
        scenario = base / "next_open_15bp_2pct"
        signals = pd.read_parquet(scenario / "signal_board.parquet")
        executions = pd.read_parquet(scenario / "execution_board.parquet")
        assert executions.filled_shares.gt(0).any()
        assert not pd.read_parquet(scenario / "holdings.parquet").empty
        if sid == FUND_ID:
            assert signals.signal_date.min() == pd.Timestamp("2025-05-05")
            assert signals.fund_up.ge(3).all()
        elif sid == STR_ID:
            assert (signals.score == -signals.str_value).all()
        else:
            assert signals.signal_date.tolist() == [event_date]
            assert signals.stock_code.tolist() == [event_code]
            assert executions.entry_date.tolist() == [pd.Timestamp("2025-05-22")]
