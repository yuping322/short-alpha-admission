import json
from pathlib import Path

import pandas as pd

from short_alpha_admission.paper_report import generate_paper_session_report


def _base_session(tmp_path: Path, *, signals: pd.DataFrame, orders: pd.DataFrame) -> Path:
    session = tmp_path / "sessions" / "trade_date=2026-07-27"
    session.mkdir(parents=True)
    pd.DataFrame([{
        "trade_date": "2026-07-27",
        "strategy_count": 1,
        "signal_count": len(signals),
        "simulated_order_count": len(orders),
        "fill_ratio": 0.0,
    }]).to_csv(session / "deviation_summary.csv", index=False)
    pd.DataFrame([{
        "strategy_id": "alpha", "run_state": "SHADOW", "status": "READY", "reason": "",
    }]).to_csv(session / "strategy_status.csv", index=False)
    pd.DataFrame([{
        "strategy_id": "alpha", "dataset_id": "stock_daily", "status": "PASS", "reason": "ok", "row_count": 10,
    }]).to_parquet(session / "data_health.parquet", index=False)
    signals.to_parquet(session / "signals.parquet", index=False)
    orders.to_parquet(session / "planned_orders.parquet", index=False)
    for name in ("fills.parquet", "holdings.parquet", "daily_pnl.parquet"):
        pd.DataFrame().to_parquet(session / name, index=False)
    (session / "manifest.json").write_text(
        json.dumps({"status": "COMPLETE", "previous_session": None}), encoding="utf-8"
    )
    return session


def test_report_explains_successful_zero_signal_session(tmp_path: Path) -> None:
    session = _base_session(tmp_path, signals=pd.DataFrame(), orders=pd.DataFrame())
    report = generate_paper_session_report(session, run_id="book_alpha")
    text = report.read_text(encoding="utf-8")
    assert "本交易日没有生成信号" in text
    assert "不代表流水线失败" in text
    assert "筛选结果为 0" in text
    assert "SHADOW" in text


def test_report_shows_planned_orders_and_explains_first_session(tmp_path: Path) -> None:
    signals = pd.DataFrame([{
        "strategy_id": "alpha", "stock_code": "000001", "signal_date": "2026-07-27", "score": 1.0,
    }])
    orders = signals.assign(
        planned_entry_date="2026-07-28", paper_status="PENDING_T_PLUS_1", run_state="SHADOW",
        portfolio_weight=0.01,
    )
    session = _base_session(tmp_path, signals=signals, orders=orders)
    report = generate_paper_session_report(session, run_id="book_alpha")
    text = report.read_text(encoding="utf-8")
    assert "已有计划单，尚未到 T+1 成交日" in text
    assert "这是该账本的首个 session" in text
    assert "Planned T+1 Entries" in text
    assert "PENDING_T_PLUS_1" in text
    assert "2026-07-28" in text
    assert "Planned T+1</div><div class=\"value\">1" in text
    assert "Fills</div><div class=\"value\">0" in text
