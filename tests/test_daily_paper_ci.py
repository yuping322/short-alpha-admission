"""Unit tests for scripts/run_daily_paper_ci.py (holiday skip & rich Chinese dashboard renderer)."""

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

    is_open_sat, reason_sat = check_a_share_trading_day("2026-10-03", tmp_path, allow_remote_lookup=False)
    assert is_open_sat is False
    assert "周末" in reason_sat

    is_open_hol, reason_hol = check_a_share_trading_day("2026-10-01", tmp_path, allow_remote_lookup=False)
    assert is_open_hol is False
    assert "休市" in reason_hol

    is_open_ok, _ = check_a_share_trading_day("2026-10-08", tmp_path, allow_remote_lookup=False)
    assert is_open_ok is True
    assert is_first_trading_day_of_month("2026-10-08", tmp_path) is True
    assert is_first_trading_day_of_month("2026-10-09", tmp_path) is False


def test_render_daily_report_markdown_formats_rich_dashboard_with_names_and_nav(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    (data_root / "tushare" / "stock_basic").mkdir(parents=True)
    (data_root / "benchmark").mkdir(parents=True)
    (data_root / "cross_asset").mkdir(parents=True)

    pd.DataFrame([
        {"stock_code": "sh.600000", "name": "浦发银行"},
        {"stock_code": "sz.000001", "name": "平安银行"},
        {"stock_code": "sh.600519", "name": "贵州茅台"},
    ]).to_parquet(data_root / "tushare" / "stock_basic" / "static.parquet", index=False)

    pd.DataFrame([
        {"trade_date": "2026-12-03", "close": 5800.0, "daily_return": -0.005},
        {"trade_date": "2026-12-04", "close": 5858.0, "daily_return": 0.010},
    ]).to_parquet(data_root / "benchmark" / "benchmark_csi1000.parquet", index=False)
    pd.DataFrame([
        {"trade_date": "2026-12-04", "close": 6500.0, "daily_return": 0.005},
    ]).to_parquet(data_root / "benchmark" / "benchmark_zz500.parquet", index=False)

    pd.DataFrame([
        {"trade_date": "2026-12-03", "pcr_volume": 0.72},
        {"trade_date": "2026-12-04", "pcr_volume": 0.94},
    ]).to_parquet(data_root / "cross_asset" / "option_pcr.parquet", index=False)

    sessions_root = tmp_path / "book" / "sessions"
    s_prev = sessions_root / "trade_date=2026-12-03"
    session = sessions_root / "trade_date=2026-12-04"
    s_prev.mkdir(parents=True)
    session.mkdir(parents=True)

    pd.DataFrame([{"trade_date": "2026-12-03", "net_return": 0.0030, "active_strategy_count": 10}]).to_parquet(
        s_prev / "portfolio_daily_pnl.parquet", index=False
    )

    pd.DataFrame([
        {"strategy_id": "val_lowvol_liquid_20d_v1", "dataset_id": "stock_daily", "status": "PASS", "reason": "ok"},
        {"strategy_id": "sniper_panic_pcr_breadth_v1", "dataset_id": "option_pcr", "status": "PASS", "reason": "ok"},
    ]).to_parquet(session / "data_health.parquet", index=False)

    pd.DataFrame([
        {"stock_code": "sh.600000", "industry": "银行", "feasible_weight": 0.03, "contributing_strategy_count": 2},
        {"stock_code": "sz.000001", "industry": "银行", "feasible_weight": 0.02, "contributing_strategy_count": 1},
        {"stock_code": "sh.600519", "industry": "食品饮料", "feasible_weight": 0.04, "contributing_strategy_count": 1},
    ]).to_parquet(session / "portfolio_targets.parquet", index=False)

    pd.DataFrame([
        {"strategy_id": "sniper_panic_pcr_breadth_v1", "stock_code": "sh.600519", "feasible_portfolio_weight": 0.04},
        {"strategy_id": "csi500_ind_pv_val_20d_v1", "stock_code": "sh.600000", "feasible_portfolio_weight": 0.03},
    ]).to_parquet(session / "planned_orders.parquet", index=False)

    pd.DataFrame([
        {"strategy_id": "sniper_panic_pcr_breadth_v1", "net_return": 0.0125, "capital_usage": 0.07, "active_positions": 20},
        {"strategy_id": "csi500_ind_pv_val_20d_v1", "net_return": -0.0040, "capital_usage": 0.05, "active_positions": 40},
    ]).to_parquet(session / "daily_pnl.parquet", index=False)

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
        {"action": "BUY", "stock_code": "sh.600519", "industry": "食品饮料", "current_weight": 0.0, "target_weight": 0.04, "order_shares": 200, "order_notional": 30000.0, "delta_weight": 0.04},
        {"action": "SELL", "stock_code": "sz.000001", "industry": "银行", "current_weight": 0.03, "target_weight": 0.02, "order_shares": 800, "order_notional": 10000.0, "delta_weight": -0.01},
    ]).to_parquet(session / "netted_orders.parquet", index=False)

    pd.DataFrame([
        {"stock_code": "sh.600519", "can_enter": True, "slippage_bps": 10.0, "reject_reason": ""},
        {"stock_code": "sh.600000", "can_enter": False, "slippage_bps": 10.0, "reject_reason": "limit_up_locked"},
    ]).to_parquet(session / "fills.parquet", index=False)

    etf_targets = pd.DataFrame([
        {"signal_date_str": "2026-12-04", "security_code": "511360.SH", "target_weight": 0.8},
        {"signal_date_str": "2026-12-04", "security_code": "511090.SH", "target_weight": 0.2},
    ])

    etf_dir = tmp_path / "etf_latest"
    etf_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([
        {"trade_date": "2026-12-03", "strategy_id": "etf_defense_momentum_no_equity", "scenario_id": "20bp_stress", "net_return": 0.0020},
        {"trade_date": "2026-12-04", "strategy_id": "etf_defense_momentum_no_equity", "scenario_id": "20bp_stress", "net_return": 0.0035},
        {"trade_date": "2026-12-03", "strategy_id": "etf_defense_risk_parity_no_equity", "scenario_id": "20bp_stress", "net_return": 0.0015},
        {"trade_date": "2026-12-04", "strategy_id": "etf_defense_risk_parity_no_equity", "scenario_id": "20bp_stress", "net_return": 0.0025},
    ]).to_parquet(etf_dir / "standalone_strategy_daily_pnl.parquet", index=False)

    md = render_daily_report_markdown(
        trade_date="2026-12-04",
        profile_id="live_low_turnover_v1",
        book_id="live_low_turnover_v1_rehearsal",
        book_kind="REHEARSAL",
        session_dir=session,
        refresh_status="COMPLETE",
        data_root=data_root,
        etf_targets=etf_targets,
        etf_status="COMPLETE",
        etf_dir=etf_dir,
        monthly_rebalance_due=True,
        runtime_context_path=tmp_path / "runtime_context_2026-12-04.yaml",
    )

    assert "## 0. 今日市场与组合核心仪表盘" in md
    assert "贵州茅台" in md
    assert "浦发银行" in md
    assert "511360.SH` 短融ETF" in md
    assert "🔥 触发恐慌信号!" in md
    assert "+1.25%" in md
    assert "## 2. 次日目标持仓行业分布 Top 10" in md
    assert "## 3. 次日净额调仓单" in md
    assert "## 4. 当前目标持仓股票" in md
    assert "## 5. 近期累计净值走势 & 成交拦截审计" in md
    assert "跨资产无权益ETF动量" in md
    assert "跨资产无权益ETF风险平价" in md
    assert "+0.35%" in md
    assert "limit_up_locked" in md
    assert "2/2 PASS" in md
    assert "✅ 无告警" in md


def test_etf_refresh_keeps_previous_snapshot_on_failure(tmp_path: Path, monkeypatch) -> None:
    from scripts import run_daily_paper_ci as runner

    def acquire(_token, start, end, source):
        assert start == "2019-01-01"
        assert end in {"2026-12-08", "2026-12-09"}
        source.mkdir()

    def research(_source, output, start, end, _returns):
        assert start == "2020-01-01"
        output.mkdir()
        pd.DataFrame([
            {"strategy_id": "etf_defense_momentum_no_equity", "cadence": cadence,
             "signal_date": "2026-12-07", "security_code": "511360.SH", "target_weight": 1.0}
            for cadence in ("monthly", "biweekly")
        ]).to_parquet(output / "etf_targets.parquet")
        pd.DataFrame([
            {"strategy_id": sid, "scenario_id": "next_open_monthly_10bp", "trade_date": end, "net_return": 0.001}
            for sid in ("etf_defense_momentum_no_equity", "etf_defense_risk_parity_no_equity")
        ]).to_parquet(output / "standalone_strategy_daily_pnl.parquet")

    monkeypatch.setattr(runner, "acquire_etf_sources", acquire)
    monkeypatch.setattr(runner, "run_etf_research", research)
    targets, status, snapshot = runner.refresh_etf_snapshot(
        root=tmp_path, trade_date="2026-12-08", token="test", refresh=True,
    )
    assert status == "COMPLETE"
    assert list(targets["cadence"]) == ["monthly"]
    assert snapshot is not None
    original = {path.name: path.read_bytes() for path in snapshot.iterdir()}

    def rejected(*_args):
        raise ValueError("insufficient warm-up")

    monkeypatch.setattr(runner, "run_etf_research", rejected)
    _, status, reused = runner.refresh_etf_snapshot(root=tmp_path, trade_date="2026-12-08", token="test", refresh=True)
    assert status == "COMPLETE"
    assert reused == snapshot
    targets, status, fallback = runner.refresh_etf_snapshot(
        root=tmp_path, trade_date="2026-12-09", token="test", refresh=True,
    )
    assert status == "WARN:ValueError"
    assert list(targets["signal_date_str"]) == ["2026-12-07"]
    assert fallback == snapshot
    assert {path.name: path.read_bytes() for path in snapshot.iterdir()} == original


def test_daily_report_does_not_replace_missing_benchmark_with_zero(tmp_path: Path) -> None:
    session = tmp_path / "sessions" / "trade_date=2026-12-08"
    session.mkdir(parents=True)
    pd.DataFrame([{"trade_date": "2026-12-08", "net_return": -0.05}]).to_parquet(
        session / "portfolio_daily_pnl.parquet",
    )
    result = render_daily_report_markdown(
        trade_date="2026-12-08", profile_id="live_low_turnover_v1", book_id="candidate",
        book_kind="REHEARSAL", session_dir=session, refresh_status="COMPLETE", etf_status="WARN:ValueError",
    )
    assert "累计超额 **-**" in result
    assert "最大回撤 `-5.00%`" in result
    assert "ETF 通道降级" in result


def test_daily_report_renders_dynamic_weights_and_shadow_pnl(tmp_path: Path) -> None:
    session = tmp_path / "sessions" / "trade_date=2026-12-11"
    session.mkdir(parents=True)
    pd.DataFrame([{"trade_date": "2026-12-11", "net_return": 0.002}]).to_parquet(
        session / "portfolio_daily_pnl.parquet", index=False,
    )
    pd.DataFrame([
        {
            "strategy_id": "structure_repair_buf_v1",
            "run_state": "ACTIVE",
            "status": "READY",
            "current_signal_count": 30,
            "planned_order_count": 5,
            "reason": "",
            "execution_status": "SUCCEEDED",
        },
        {
            "strategy_id": "ind_neutral_val_lowvol_20d_v1",
            "run_state": "SHADOW",
            "status": "OBSERVATION_ONLY",
            "current_signal_count": 25,
            "planned_order_count": 0,
            "reason": "zero_allocation_observation",
            "execution_status": "SUCCEEDED",
        },
    ]).to_csv(session / "strategy_status.csv", index=False)

    md = render_daily_report_markdown(
        trade_date="2026-12-11",
        profile_id="live_low_turnover_50w_v1",
        book_id="live_low_turnover_50w_v0139",
        book_kind="REHEARSAL",
        session_dir=session,
        refresh_status="COMPLETE",
        allocation_weights={"structure_repair_buf_v1": 0.07},
        shadow_pnl={"ind_neutral_val_lowvol_20d_v1": {"net_return": 0.0065, "cum_return": 0.024, "days": 5.0}},
    )
    assert "结构修复缓冲15d(7%)" in md
    assert "| 影子策略 | 观察状态 | 当日净收益 | 累计净收益 |" in md
    assert "+0.65%" in md
    assert "+2.40%** (5日)" in md


def test_etf_refresh_prunes_old_snapshots(tmp_path: Path, monkeypatch) -> None:
    from scripts import run_daily_paper_ci as runner

    def acquire(_token, _start, _end, source):
        source.mkdir()

    def research(_source, output, _start, end, _returns):
        output.mkdir()
        pd.DataFrame([
            {"strategy_id": "etf_defense_momentum_no_equity", "cadence": "monthly",
             "signal_date": end, "security_code": "511360.SH", "target_weight": 1.0}
        ]).to_parquet(output / "etf_targets.parquet")
        pd.DataFrame([
            {"strategy_id": sid, "scenario_id": "next_open_monthly_10bp", "trade_date": end, "net_return": 0.001}
            for sid in ("etf_defense_momentum_no_equity", "etf_defense_risk_parity_no_equity")
        ]).to_parquet(output / "standalone_strategy_daily_pnl.parquet")

    monkeypatch.setattr(runner, "acquire_etf_sources", acquire)
    monkeypatch.setattr(runner, "run_etf_research", research)
    for dt in ("2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"):
        _, status, _ = runner.refresh_etf_snapshot(root=tmp_path, trade_date=dt, token="t", refresh=True)
        assert status == "COMPLETE"
    snaps = [p for p in (tmp_path / "snapshots").iterdir() if p.is_dir()]
    assert len(snaps) == 2




def test_report_distinguishes_research_carry_and_rounded_orders(tmp_path: Path) -> None:
    day = "2026-12-16"
    session = tmp_path / "sessions" / f"trade_date={day}"
    session.mkdir(parents=True)
    pd.DataFrame([{"trade_date": day, "net_return": 0.0, "equity_cny": 1_000_000, "cash_cny": 1_000_000}]).to_parquet(
        session / "portfolio_daily_pnl.parquet",
    )
    pd.DataFrame([{"strategy_id": "monthly", "run_state": "ACTIVE", "status": "OBSERVATION_ONLY",
                   "current_signal_count": 0}]).to_csv(session / "strategy_status.csv", index=False)
    pd.DataFrame([{"strategy_id": "monthly", "signal_date": "2026-12-01", "stock_code": "sh.600001"}]).to_parquet(
        session / "research_signals.parquet",
    )
    pd.DataFrame([
        {"action": "BUY", "stock_code": "sh.600002", "order_notional": 14900, "delta_weight": 0.015},
        {"action": "LOT_TOO_SMALL", "stock_code": "sh.600563", "order_notional": 0, "delta_weight": 0.0108},
    ]).to_parquet(session / "netted_orders.parquet")
    md = render_daily_report_markdown(
        trade_date=day, profile_id="live_pure_equity_v0140", book_id="test", book_kind="REHEARSAL",
        session_dir=session, refresh_status="COMPLETE",
    )
    assert "sh.600001" not in md
    assert "仅观察模式" in md
    assert "买入 **1** 笔" in md and "买单占收盘净资产 **1.49%**" in md
    assert "未下单的标的包括 `sh.600563`" in md
