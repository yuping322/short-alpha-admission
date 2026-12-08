"""Unit tests for scripts/run_daily_paper_ci.py (holiday skip & Chinese Markdown reporter)."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from scripts.run_daily_paper_ci import (
    check_a_share_trading_day,
    is_first_trading_day_of_month,
    render_daily_report_markdown,
)


def test_check_a_share_trading_day_respects_weekends_and_local_calendar(tmp_path: Path) -> None:
    cal_dir = tmp_path / "tushare" / "trade_cal"
    cal_dir.mkdir(parents=True)
    pd.DataFrame([
        {"trade_date": "2026-10-01", "is_open": 0},
        {"trade_date": "2026-10-08", "is_open": 1},
        {"trade_date": "2026-10-09", "is_open": 1},
    ]).to_parquet(cal_dir / "all.parquet", index=False)

    # Saturday
    is_open_sat, reason_sat = check_a_share_trading_day("2026-10-03", tmp_path, allow_remote_lookup=False)
    assert is_open_sat is False
    assert "周末" in reason_sat

    # National Day holiday (Thursday)
    is_open_hol, reason_hol = check_a_share_trading_day("2026-10-01", tmp_path, allow_remote_lookup=False)
    assert is_open_hol is False
    assert "休市" in reason_hol

    # First open trading day after holiday
    is_open_ok, _ = check_a_share_trading_day("2026-10-08", tmp_path, allow_remote_lookup=False)
    assert is_open_ok is True
    assert is_first_trading_day_of_month("2026-10-08", tmp_path) is True
    assert is_first_trading_day_of_month("2026-10-09", tmp_path) is False


def test_render_daily_report_markdown_formats_all_six_sections(tmp_path: Path) -> None:
    session = tmp_path / "session"
    session.mkdir()

    pd.DataFrame([
        {"strategy_id": "val_lowvol_liquid_20d_v1", "dataset_id": "stock_daily", "status": "PASS", "reason": "ok"},
        {"strategy_id": "sniper_panic_pcr_breadth_v1", "dataset_id": "option_pcr", "status": "PASS", "reason": "ok"},
    ]).to_parquet(session / "data_health.parquet", index=False)

    pd.DataFrame([
        {"stock_code": "sh.600000", "industry": "银行", "feasible_weight": 0.03},
        {"stock_code": "sz.000001", "industry": "银行", "feasible_weight": 0.02},
        {"stock_code": "sh.600519", "industry": "食品饮料", "feasible_weight": 0.04},
    ]).to_parquet(session / "portfolio_targets.parquet", index=False)

    pd.DataFrame([
        {
            "strategy_id": "sniper_panic_pcr_breadth_v1",
            "run_state": "ACTIVE",
            "status": "READY",
            "current_signal_count": 20,
            "planned_order_count": 20,
            "reason": "",
            "execution_status": "SUCCEEDED",
        },
        {
            "strategy_id": "csi500_ind_pv_val_20d_v1",
            "run_state": "ACTIVE",
            "status": "READY",
            "current_signal_count": 40,
            "planned_order_count": 40,
            "reason": "",
            "execution_status": "SUCCEEDED",
        },
        {
            "strategy_id": "ind_neutral_val_lowvol_20d_v1",
            "run_state": "SHADOW",
            "status": "OBSERVATION_ONLY",
            "current_signal_count": 30,
            "planned_order_count": 0,
            "reason": "zero_allocation_observation",
            "execution_status": "SUCCEEDED",
        },
    ]).to_csv(session / "strategy_status.csv", index=False)

    pd.DataFrame([{"trade_date": "2026-12-04", "net_return": 0.0042, "active_strategy_count": 12}]).to_parquet(
        session / "portfolio_daily_pnl.parquet", index=False
    )
    pd.DataFrame([
        {"action": "BUY", "order_notional": 30000.0, "delta_weight": 0.03},
        {"action": "SELL", "order_notional": 10000.0, "delta_weight": -0.01},
    ]).to_parquet(session / "netted_orders.parquet", index=False)

    etf_targets = pd.DataFrame([
        {"signal_date_str": "2026-12-04", "security_code": "511360.SH", "target_weight": 0.8},
        {"signal_date_str": "2026-12-04", "security_code": "511090.SH", "target_weight": 0.2},
    ])

    md = render_daily_report_markdown(
        trade_date="2026-12-04",
        profile_id="live_low_turnover_v1",
        book_id="live_low_turnover_v1_rehearsal",
        book_kind="REHEARSAL",
        session_dir=session,
        refresh_status="COMPLETE",
        etf_targets=etf_targets,
        etf_status="COMPLETE",
        monthly_rebalance_due=True,
        runtime_context_path=tmp_path / "runtime_context_2026-12-04.yaml",
    )

    assert "## 1. 数据源健康度" in md
    assert "2/2 PASS" in md
    assert "## 2. 组合总览与风控集中度" in md
    assert "511360.SH" in md
    assert "触发恐慌信号!" in md
    assert "## 4. SHADOW 影子观察池记录" in md
    assert "## 5. 今日绩效与次日净额调仓摘要" in md
    assert "### 主要调仓单 Top 15" in md
    assert "### 当前目标持仓 Top 20" in md
    assert "sh.600519" in md
    assert "+0.42%" in md
    assert "- 无告警" in md
