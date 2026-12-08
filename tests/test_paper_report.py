import json
from pathlib import Path

import pandas as pd

from short_alpha_admission.paper.report import generate_paper_book_report, generate_paper_session_report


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
    assert "独立账本净值走势" in text
    assert "当日选股信号" in text
    assert "T+1 计划单 / Planned T+1 Entries" in text
    assert "成交执行汇总" in text
    assert "成交明细" in text
    assert "持仓明细" in text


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


def test_report_includes_history_execution_manifest_and_searchable_full_details(tmp_path: Path) -> None:
    signals = pd.DataFrame([{
        "strategy_id": "alpha", "strategy_version": "v1", "stock_code": "sz.000001",
        "signal_date": "2026-07-27", "score": 1.2, "rank_pct": 1.0,
        "target_weight": 0.05, "hold_days": 5, "entry_model": "next_vwap",
        "known_at": "2026-07-27T15:30:00", "source_quality": "PIT_PASS",
    }])
    orders = signals.assign(
        planned_entry_date="2026-07-28", paper_status="PENDING_T_PLUS_1", run_state="SHADOW",
        portfolio_weight=0.01,
    )
    session = _base_session(tmp_path, signals=signals, orders=orders)
    pd.DataFrame([{
        "strategy_id": "alpha", "stock_code": "sz.000001", "signal_date": "2026-07-26",
        "entry_date": "2026-07-27", "execution_status": "PARTIAL", "can_enter": True,
        "requested_notional": 100_000.0, "filled_notional": 50_000.0,
        "requested_shares": 10_000, "filled_shares": 5_000,
        "model_entry_price": 10.0, "paper_fill_price": 10.0, "fill_ratio": 0.5, "reject_reason": "",
    }]).to_parquet(session / "fills.parquet", index=False)
    pd.DataFrame([{
        "strategy_id": "alpha", "stock_code": "sz.000001", "trade_date": "2026-07-27",
        "weight": 0.005, "requested_notional": 100_000.0, "filled_notional": 50_000.0,
        "net_contribution": 0.001, "run_state": "SHADOW",
    }]).to_parquet(session / "holdings.parquet", index=False)
    history = pd.DataFrame([
        {"strategy_id": "alpha", "trade_date": "2026-07-26", "net_return": 0.01, "capital_usage": 0.1},
        {"strategy_id": "alpha", "trade_date": "2026-07-27", "net_return": -0.005, "capital_usage": 0.2},
    ])
    history.to_parquet(session.parent.parent / "paper_daily_pnl.parquet", index=False)
    history.tail(1).to_parquet(session / "daily_pnl.parquet", index=False)
    manifest = json.loads((session / "manifest.json").read_text(encoding="utf-8"))
    manifest.update({
        "book_kind": "FORWARD", "trade_date": "2026-07-27", "created_at": "2026-07-27T19:30:00+08:00",
        "data_release_id": "release-hash", "config_sha256": "config-hash",
        "execution_contract": {"slippage_mode": "fixed"}, "artifacts": {"signals.parquet": "abc"},
        "data_snapshot": {"reads": [{
            "dataset_id": "fina_indicator", "status": "WARN", "issues": [],
            "unit_contract": "financial indicator ratios as decimal",
        }]},
    })
    (session / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    text = generate_paper_session_report(session, run_id="book_alpha").read_text(encoding="utf-8")

    assert "Cumulative Return" in text and "Max Drawdown" in text
    assert "独立账本净值走势" in text
    assert "成交执行汇总" in text and "50.00%" in text
    assert "运行契约与不可变证据" in text and "release-hash" in text
    assert "netprofit_yoy=percentage_points" in text
    assert "Recorded Units (if corrected)" in text
    assert "financial indicator ratios as decimal" in text
    assert "当日选股信号" in text and "sz.000001" in text
    assert "detail-search" in text and "全部 · 1 行" in text


def test_book_report_includes_portfolio_equity_and_holdings(tmp_path: Path) -> None:
    book = tmp_path / "book"
    (book / "sessions").mkdir(parents=True)
    pd.DataFrame([
        {"trade_date": "2026-07-29", "net_return": 0.01},
        {"trade_date": "2026-07-30", "net_return": -0.005},
    ]).to_parquet(book / "paper_portfolio_daily_pnl.parquet", index=False)
    pd.DataFrame([{
        "strategy_id": "alpha", "stock_code": "000001", "weight": 0.05,
        "filled_notional": 100.0, "exit_status": "OPEN", "day_index": 1,
    }]).to_parquet(book / "paper_holdings.parquet", index=False)
    (book / "manifest.json").write_text(json.dumps({
        "strategies": [{"strategy_id": "alpha"}],
    }), encoding="utf-8")
    report = generate_paper_book_report(book, run_id="book")
    text = report.read_text(encoding="utf-8")
    assert "历史组合收益与资金使用" in text
    assert "独立账本净值走势" in text
    assert "持仓明细" in text
    assert "<svg" in text


def test_book_report_compacts_empty_strategy_sections(tmp_path: Path) -> None:
    book = tmp_path / "book"
    session = _base_session(book, signals=pd.DataFrame(), orders=pd.DataFrame())
    status = pd.read_csv(session / "strategy_status.csv")
    status.loc[0, "status"] = "NO_SIGNAL"
    status["reason"] = status["reason"].astype(object)
    status.loc[0, "reason"] = "industry_gate_closed"
    status.to_csv(session / "strategy_status.csv", index=False)
    (book / "manifest.json").write_text(
        json.dumps({"strategies": [{"strategy_id": "alpha"}]}), encoding="utf-8",
    )

    text = generate_paper_book_report(book, run_id="book").read_text(encoding="utf-8")

    assert "当日选股信号" not in text
    assert "T+1 计划单 / Planned T+1 Entries" not in text
    assert "成交明细" not in text
    assert "当前策略状态" in text
    assert "NO_SIGNAL" in text
    assert "industry_gate_closed" in text
    assert '<div class="empty">' not in text


def test_book_report_does_not_invent_session_rows_from_portfolio_pnl(tmp_path: Path) -> None:
    book = tmp_path / "book"
    (book / "sessions").mkdir(parents=True)
    pd.DataFrame([{
        "strategy_id": "alpha", "trade_date": "2026-07-29", "net_return": 0.01,
        "capital_usage": 0.1,
    }]).to_parquet(book / "paper_daily_pnl.parquet", index=False)
    (book / "manifest.json").write_text(
        json.dumps({"strategies": [{"strategy_id": "alpha"}]}), encoding="utf-8",
    )

    text = generate_paper_book_report(book, run_id="book").read_text(encoding="utf-8")

    assert "Daily Summary" not in text


def test_rehearsal_report_flags_multi_strategy_diagnostic_book(tmp_path: Path) -> None:
    book = tmp_path / "rehearsal_book_2026-07-29"
    session = _base_session(book, signals=pd.DataFrame(), orders=pd.DataFrame())
    status = pd.read_csv(session / "strategy_status.csv", dtype={"reason": "string"})
    extra = pd.DataFrame([{"strategy_id": "beta", "run_state": "SHADOW", "status": "READY", "reason": ""}])
    status = pd.concat([status, extra], ignore_index=True)
    status.to_csv(session / "strategy_status.csv", index=False)
    (book / "manifest.json").write_text(json.dumps({
        "book_kind": "REHEARSAL", "strategies": [{"strategy_id": "alpha"}, {"strategy_id": "beta"}],
    }), encoding="utf-8")

    text = generate_paper_book_report(book, run_id="rehearsal_book").read_text(encoding="utf-8")

    assert "REHEARSAL 演练账本提示" in text
    assert "unified_portfolio_v1" in text


def test_report_displays_research_signals_and_gate_observations(tmp_path: Path) -> None:
    session = _base_session(tmp_path, signals=pd.DataFrame(), orders=pd.DataFrame())
    pd.DataFrame([{
        "strategy_id": "alpha", "stock_code": "sh.600000", "signal_date": "2026-07-27",
        "score": 1.0, "evaluation_mode": "factor_research",
    }]).to_parquet(session / "research_signals.parquet", index=False)
    pd.DataFrame([{
        "strategy_id": "alpha", "trade_date": "2026-07-27", "gate_open": False,
        "gate_limit_hot": True, "gate_trend_recovery": True,
        "gate_pcr_below_mean": False, "pcr_z20": 0.84, "n_candidates": 0,
    }]).to_parquet(session / "research_observations.parquet", index=False)

    text = generate_paper_session_report(session, run_id="book_alpha").read_text(encoding="utf-8")

    assert "本交易日仅生成研究观察信号" in text
    assert "研究观察信号" in text
    assert "研究诊断 / Gate Observations" in text
    assert "pcr_z20" in text
