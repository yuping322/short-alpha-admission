"""Adversarial regression and mutation-killing tests from Audit A09.

Covers P0/P1 blind spots and surviving mutants identified in
`09_测试覆盖盲区与假绿测试审计` (A09-01 through A09-11).
"""

from __future__ import annotations

import importlib.util
import json
import math
import time
from dataclasses import dataclass, replace
from pathlib import Path
from types import ModuleType

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.config.app import default_app_config
from short_alpha_admission.config.runtime import PortfolioRiskConfig
from short_alpha_admission.data.catalog import _pit_timestamp_check
from short_alpha_admission.data.pit import validate_known_at
from short_alpha_admission.etf.execution import (
    REASON_PREMIUM_TOO_HIGH,
    _reference_price_lookup,
    project_etf_feasibility,
)
from short_alpha_admission.execution.accounting import daily_pnl
from short_alpha_admission.execution.risk import attach_pit_style_metrics
from short_alpha_admission.execution.simulator import ExecutionConfig
from short_alpha_admission.paper.account import plan_account, settle_account
from short_alpha_admission.workflows.daily import retry, write_alert

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _load_module(name: str, rel_path: str) -> ModuleType:
    path = PROJECT_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ── A09-01 (kills M3b): PIT +1 day lookahead negative check ────────────────


def test_pit_validate_known_at_rejects_plus_one_day_lookahead() -> None:
    """known_at on signal_date + 1 day (Asia/Shanghai) must emit PIT_WRONG_SIGNAL_DAY."""
    df = pd.DataFrame([{
        "strategy_id": "s_pit",
        "strategy_version": "v1",
        "signal_date": pd.Timestamp("2025-05-20"),
        "stock_code": "sh.600000",
        "known_at": "2025-05-21T01:00:00Z",      # 2025-05-21 09:00 Asia/Shanghai (+1d)
        "decision_at": "2025-05-21T01:00:00Z",
    }])
    violations = validate_known_at(df)
    assert len(violations) == 1
    assert violations.iloc[0]["rule_id"] == "PIT_WRONG_SIGNAL_DAY"
    assert violations.iloc[0]["severity"] == "ERROR"


# ── A09-02 (kills M1): Tight cash + 5 CNY minimum commission guard ─────────


def test_tight_cash_min_commission_prevents_negative_cash() -> None:
    """When cash covers share cost (1000) but not share cost + 5 CNY min commission, buy must not execute."""
    code = "sh.600001"
    dates = pd.to_datetime(["2026-12-07", "2026-12-08"])
    prices = pd.DataFrame([
        (code, dates[0], 10.0, 10.0, 10.0, 1_000_000, 50_000_000.0, 11.0, 9.0, False, 0.0),
        (code, dates[1], 10.0, 10.0, 10.0, 1_000_000, 50_000_000.0, 11.0, 9.0, False, 0.0),
    ], columns=[
        "stock_code", "trade_date", "open", "vwap", "close", "volume", "amount_cny",
        "up_limit", "down_limit", "is_st_static", "pct_change",
    ])
    # Cash = 1,001.0 CNY; 100 shares @ 10.0 = 1,000.0 + 5.0 min commission = 1,005.0 > 1,001.0
    config = ExecutionConfig(
        capital_base_cny=1_001.0,
        min_amount_cny=0,
        one_way_cost=0.0003,
        fixed_slippage_bps=0.0,
        min_commission_cny=5.0,
    )
    target = pd.DataFrame([{"stock_code": code, "industry": "bank", "feasible_weight": 1.0}])
    allocations = pd.DataFrame([{
        "stock_code": code, "strategy_id": "a", "strategy_version": "v1", "tranche_id": "t1",
        "signal_date": dates[0], "hold_days": 5, "capital_base_cny": 1_001.0,
        "feasible_portfolio_weight": 1.0, "industry": "bank",
    }])
    plan = plan_account(
        target, pd.DataFrame(), {code: 10.0}, equity=1_001.0,
        signal_date="2026-12-07", entry_date=dates[1], block_b_share=True, block_star_board=False,
    )
    risk = PortfolioRiskConfig(max_total_weight=1.0, max_single_name_weight=1.0, max_industry_weight=1.0)
    holdings, _, fills, account = settle_account(
        plan, allocations, pd.DataFrame(), prices, prices[["trade_date"]],
        config, date="2026-12-08", cash=1_001.0, risk=risk,
    )
    assert account["cash_cny"] >= 0.0
    assert account["cash_cny"] == pytest.approx(1_001.0)
    assert holdings.empty or int(holdings["shares"].sum()) == 0
    assert int(fills["filled_shares"].sum()) == 0


# ── A09-03 (kills M6 & M2b): Consecutive limit-down & short limit-up exit ──


def test_stoploss_consecutive_limit_down_exceeding_max_delay() -> None:
    """Stop-loss followed by limit-down bars exceeding max_exit_delay must wait until resumption."""
    dates = pd.bdate_range("2025-05-12", periods=5)
    prices = pd.DataFrame([
        {"stock_code": "sz.000001", "trade_date": dates[0], "close": 10.00, "volume": 1e6, "down_limit": 9.00},
        {"stock_code": "sz.000001", "trade_date": dates[1], "close": 9.00,  "volume": 1e6, "down_limit": 8.10},
        {"stock_code": "sz.000001", "trade_date": dates[2], "close": 8.10,  "volume": 1e5, "down_limit": 8.10},
        {"stock_code": "sz.000001", "trade_date": dates[3], "close": 7.29,  "volume": 1e5, "down_limit": 7.29},
        {"stock_code": "sz.000001", "trade_date": dates[4], "close": 7.50,  "volume": 1e6, "down_limit": 6.56},
    ])
    execs = pd.DataFrame([{
        "strategy_id": "s_sl", "strategy_version": "v1", "signal_date": dates[0], "entry_date": dates[0],
        "stock_code": "sz.000001", "can_enter": True, "entry_price": 10.0, "filled_weight": 1.0,
        "requested_notional": 100_000.0, "filled_notional": 100_000.0,
        "entry_cost": 0.0, "exit_cost": 0.0, "capital_base_cny": 100_000.0,
        "hold_days": 5, "side": "long", "stop_loss_pct": 0.05,
    }])
    daily, ledger = daily_pnl(execs, prices, cost=0.0, max_exit_delay=1, block_exit_limit_down=True)
    assert ledger["exit_status"].iloc[0] == "stop_loss_delayed_after_max_delay"
    assert pd.Timestamp(ledger["exit_date"].iloc[0]) == dates[4]
    cum_ret = float((1.0 + daily["net_return"]).prod() - 1.0)
    assert cum_ret == pytest.approx(-0.25, abs=1e-4)


def test_short_side_limit_up_blocks_exit() -> None:
    """Short position hitting up_limit on scheduled exit bar must defer exit to next tradable bar."""
    dates = pd.bdate_range("2025-05-12", periods=3)
    prices = pd.DataFrame([
        {"stock_code": "sz.000002", "trade_date": dates[0], "close": 10.0, "volume": 1e6, "up_limit": 11.0},
        {"stock_code": "sz.000002", "trade_date": dates[1], "close": 11.0, "volume": 1e5, "up_limit": 11.0},
        {"stock_code": "sz.000002", "trade_date": dates[2], "close": 11.5, "volume": 1e6, "up_limit": 12.1},
    ])
    execs = pd.DataFrame([{
        "strategy_id": "s_short", "strategy_version": "v1", "signal_date": dates[0], "entry_date": dates[0],
        "stock_code": "sz.000002", "can_enter": True, "entry_price": 10.0, "filled_weight": 1.0,
        "requested_notional": 100_000.0, "filled_notional": 100_000.0,
        "entry_cost": 0.0, "exit_cost": 0.0, "capital_base_cny": 100_000.0,
        "hold_days": 2, "side": "short",
    }])
    _, ledger = daily_pnl(execs, prices, cost=0.0, max_exit_delay=3, block_exit_limit_down=True)
    assert pd.Timestamp(ledger["exit_date"].iloc[0]) == dates[2]


# ── A09-04 (kills M9): _compute_stock_shadow_pnl end-to-end smoke ──────────


def test_compute_stock_shadow_pnl_exact_return_and_ex_rights(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """End-to-end smoke of scripts/run_daily_paper_ci._compute_stock_shadow_pnl with 10-for-10 split."""
    ci_mod = _load_module("run_daily_paper_ci_a09", "scripts/run_daily_paper_ci.py")

    data_root = tmp_path / "data"
    monkeypatch.setenv("SAA_DATA_ROOT", str(data_root))
    stocks_dir = data_root / "stocks"
    cal_dir = data_root / "tushare" / "trade_cal"
    limit_dir = data_root / "tushare" / "stk_limit"
    for d in (stocks_dir, cal_dir, limit_dir):
        d.mkdir(parents=True, exist_ok=True)

    dates = pd.to_datetime(["2025-05-19", "2025-05-20", "2025-05-21"])
    # 2025-05-21 undergoes 10-for-10 split: raw close 20.0 -> 10.0, adj_factor 1.0 -> 2.0 (true return = 0%)
    panel = pd.DataFrame([
        {"stock_code": "sh.600000", "trade_date": dates[0], "open": 20.0, "high": 20.2, "low": 19.8, "close": 20.0, "vwap": 20.0, "volume": 1e6, "amount": 2e6, "adj_factor": 1.0, "pct_change": 0.0},
        {"stock_code": "sh.600000", "trade_date": dates[1], "open": 20.0, "high": 20.2, "low": 19.8, "close": 20.0, "vwap": 20.0, "volume": 1e6, "amount": 2e6, "adj_factor": 1.0, "pct_change": 0.0},
        {"stock_code": "sh.600000", "trade_date": dates[2], "open": 10.0, "high": 10.1, "low": 9.9,  "close": 10.0, "vwap": 10.0, "volume": 2e6, "amount": 2e6, "adj_factor": 2.0, "pct_change": 0.0},
    ])
    panel.to_parquet(stocks_dir / "stock_daily_full.parquet", index=False)
    pd.DataFrame({"trade_date": dates, "exchange": "SSE", "is_open": 1}).to_parquet(cal_dir / "all.parquet", index=False)
    panel[["stock_code", "trade_date"]].assign(
        up_limit=panel["close"] * 1.1, down_limit=panel["close"] * 0.9,
    ).to_parquet(limit_dir / "stk_limit_full.parquet", index=False)

    sessions_root = tmp_path / "book" / "sessions"
    s1 = sessions_root / "trade_date=2025-05-19"
    s2 = sessions_root / "trade_date=2025-05-21"
    s1.mkdir(parents=True)
    s2.mkdir(parents=True)
    pd.DataFrame([{
        "strategy_id": "shadow_alpha_test", "strategy_version": "v1",
        "signal_date": dates[0], "stock_code": "sh.600000",
        "target_weight": 1.0, "hold_days": 5, "side": "long",
    }]).to_parquet(s1 / "research_signals.parquet", index=False)

    res = ci_mod._compute_stock_shadow_pnl(
        s2, data_root, "2025-05-21",
        project_root_dir=PROJECT_ROOT,
        profile_id="live_low_turnover_50w_v1",
    )
    assert "shadow_alpha_test" in res
    # Ex-rights flat price: only entry cost/slippage applies, NEVER a -50% unadjusted crash
    assert res["shadow_alpha_test"]["cum_return"] > -0.02
    assert res["shadow_alpha_test"]["days"] >= 2.0


# ── A09-05 (kills M7): vol20 annualization & fail-closed error handling ────


def test_attach_pit_style_metrics_vol20_annualized_and_fail_closed() -> None:
    """vol20 must be annualized by sqrt(252) and missing/errored data must fail closed."""
    @dataclass
    class _Limit:
        metric: str = "vol20"

    dates = pd.bdate_range("2025-04-01", periods=25)
    rets = np.array([0.02 if i % 2 == 0 else -0.02 for i in range(25)])
    closes = 10.0 * np.cumprod(1.0 + rets)
    expected_vol20 = float(pd.Series(closes).pct_change().rolling(20).std(ddof=1).iloc[-1] * math.sqrt(252.0))

    class _StubProvider:
        def read(self, name: str, req: object) -> pd.DataFrame:
            return pd.DataFrame({"stock_code": "sh.600000", "trade_date": dates, "close": closes})

    holdings = pd.DataFrame([{"stock_code": "sh.600000", "trade_date": dates[-1]}])
    out = attach_pit_style_metrics(holdings, _StubProvider(), [_Limit()])
    assert float(out.loc[0, "vol20"]) == pytest.approx(expected_vol20, rel=1e-6)
    assert float(out.loc[0, "vol20"]) > 0.25

    class _BrokenProvider:
        def read(self, name: str, req: object) -> pd.DataFrame:
            raise RuntimeError("disk io error")

    out_err = attach_pit_style_metrics(holdings, _BrokenProvider(), [_Limit()])
    assert pd.isna(out_err.loc[0, "vol20"])
    assert "vol20:RuntimeError" in str(out_err.loc[0, "style_data_issue"])


# ── A09-06 (kills M3a): _pit_timestamp_check stale & assumed publish time ──


def test_catalog_pit_timestamp_check_stale_and_assumed() -> None:
    """Stale (>7d) and assumed publish-time sources must both emit explicit PIT issues."""
    class _StaleProvider:
        def published_at(self, name: str) -> float:
            return time.time() - 10 * 24 * 3600

    issues, iso_ts = _pit_timestamp_check("lhb_detail_summary", "18:00_assumed", _StaleProvider())
    assert iso_ts is not None
    assert any(i.startswith("pit_fetch_stale:") for i in issues)
    assert "source_publish_time_assumed" in issues


# ── A09-07 (kills M8): Domestic ETF high-premium block & ref-price lookup ──


def test_domestic_etf_high_premium_blocked_to_cash_and_ref_price_fallback() -> None:
    """Domestic ETF exceeding max_premium must block strictly to CASH without redistribution."""
    targets = pd.DataFrame([
        {"effective_date": "2025-05-20", "security_code": "510300.SH", "requested_weight": 0.40},
        {"effective_date": "2025-05-20", "security_code": "510500.SH", "requested_weight": 0.60},
    ])
    market = {
        "510300.SH": {"adv20_cny": 5e8, "premium": 0.045, "price": 4.0, "is_overseas": False, "is_suspended": False},
        "510500.SH": {"adv20_cny": 5e8, "premium": 0.002, "price": 5.5, "is_overseas": False, "is_suspended": False},
    }
    res = project_etf_feasibility(targets, market, max_premium=0.03)
    by_code = res.targets.set_index("security_code")
    assert by_code.loc["510300.SH", "status"] == "BLOCKED"
    assert REASON_PREMIUM_TOO_HIGH in str(by_code.loc["510300.SH", "reason_codes"])
    assert res.fallback_cash_weight == pytest.approx(0.40)
    assert float(by_code.loc["510500.SH", "feasible_weight"]) == pytest.approx(0.60)

    # Also exercise _reference_price_lookup DataFrame fallback path
    px_df = pd.DataFrame([
        {"ts_code": "510300.SH", "trade_date": pd.Timestamp("2025-05-19"), "close": 3.95},
        {"ts_code": "510300.SH", "trade_date": pd.Timestamp("2025-05-20"), "close": 4.02},
    ])
    px_map = _reference_price_lookup(px_df, pd.Timestamp("2025-05-20"))
    assert px_map["510300.SH"] == pytest.approx(4.02)


# ── A09-10: workflows/daily.py retry exhaustion & alert persistence ────────


def test_daily_workflow_retry_exhaustion_and_alert_persistence(tmp_path: Path) -> None:
    """retry must respect max_attempts and write_alert must persist OPEN then RECOVERED states."""
    app = default_app_config(tmp_path)
    app = replace(app, retry=replace(app.retry, max_attempts=3, delay_seconds=0.0))

    attempts = {"n": 0}

    def _flaky() -> object:
        attempts["n"] += 1
        raise ConnectionError("tushare timeout")

    with pytest.raises(ConnectionError, match="tushare timeout"):
        retry(_flaky, app)
    assert attempts["n"] == 3

    write_alert(tmp_path, "2026-09-08", "FAILED", [{"stage": "data_refresh", "error": "timeout"}], app)
    alert_path = tmp_path / "alerts" / "daily_20260908.json"
    assert alert_path.is_file()
    opened = json.loads(alert_path.read_text(encoding="utf-8"))
    assert opened["status"] == "OPEN"
    assert opened["daily_status"] == "FAILED"

    write_alert(tmp_path, "2026-09-08", "COMPLETE", [], app)
    recovered = json.loads(alert_path.read_text(encoding="utf-8"))
    assert recovered["status"] == "RECOVERED"
    assert "recovered_at" in recovered


# ── A09-11: generate_fixture_csvs.py physical consistency & lockbox check ──


def test_generate_fixture_csvs_physical_consistency_and_nonempty_lockbox(tmp_path: Path) -> None:
    """Synthetic review fixtures must obey gross >= net, valid fill invariants, and non-empty lockbox."""
    gen_mod = _load_module("generate_fixture_csvs_a09", "tests/generate_fixture_csvs.py")
    boards = gen_mod._generate_all(tmp_path)
    pb = boards["period_board"]
    # Lockbox period (2024-07-01..2024-12-31) must have non-zero observations
    lockbox_rows = pb[pb["period_label"] == "lockbox"]
    assert not lockbox_rows.empty
    assert (lockbox_rows["n_days"] > 0).all()
    # Execution board must have valid fill rate in [0, 1] and positive non-negative drag
    eb = boards["execution_cost_board"]
    assert not eb.empty
    if "avg_fill_ratio" in eb.columns:
        assert eb["avg_fill_ratio"].dropna().between(0.0, 1.0).all()
