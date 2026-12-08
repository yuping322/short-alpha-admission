from __future__ import annotations

from dataclasses import replace
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.config import config_sha256, default_app_config
from short_alpha_admission.contracts.portfolio_release import build_portfolio_approval
from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission.data.pit import validate_known_at
from short_alpha_admission.data.release import data_release_root, profile_requirements
from short_alpha_admission.execution.accounting import daily_pnl
from short_alpha_admission.execution.risk import project_account_intents
from short_alpha_admission.execution.simulator import ExecutionConfig, apply_execution
from short_alpha_admission.paper.main import _apply_paper_fill_price, estimate_model_return
from short_alpha_admission.review.gate import gate_board
from short_alpha_admission.workflows.daily import daily_exit_code, run_daily, run_one_day
from short_alpha_admission_extensions.config import ConfigCatalog
from short_alpha_admission_extensions.strategies.e5c import _industry_neutralise
from short_alpha_admission_extensions.strategies.lhb import _apply_composite_filter
from short_alpha_admission_extensions.strategies.rolling_ic_fusion import _volatility_risk_control
from short_alpha_admission_extensions.strategies.small_cap_universe import load_universe


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _make_release(
    root: Path,
    *,
    name: str,
    decision_char: str,
    policy_sha: str,
    allocations: list[dict[str, object]],
    cash_weight: float,
    valid_from: str = "2026-09-01",
) -> tuple[Path, Path]:
    decision = decision_char * 64
    total = sum(float(row["allocation"]) for row in allocations)
    release = root / f"{name}_release.json"
    release.write_text(json.dumps({
        "schema_version": "portfolio_release/1.0",
        "portfolio_release_id": f"pr-{decision[:20]}",
        "decision_sha256": decision,
        "policy_sha256": policy_sha,
        "decision_level": "STRATEGY_BUDGET",
        "status": "OPTIMAL",
        "valid_from": valid_from,
        "cash_weight": cash_weight,
        "allocations": allocations,
        "audit": {
            "status": "PASS",
            "hard_constraint_violations": [],
            "total_allocation": total,
        },
    }), encoding="utf-8")
    approval = root / f"{name}_approval.json"
    approval.write_text(json.dumps(build_portfolio_approval(
        release, approved_by="committee", approved_at="2026-09-07T18:00:00+08:00",
    )), encoding="utf-8")
    return release, approval


def _write_data_ready_release(project_root: Path, trade_date: str, config_sha: str) -> Path:
    release_dir = (
        data_release_root(project_root)
        / f"trade_date={trade_date}"
        / f"config={config_sha}"
    )
    release_dir.mkdir(parents=True, exist_ok=True)
    read_set: list[dict[str, object]] = []
    read_set_sha = hashlib.sha256(
        json.dumps(read_set, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    (release_dir / "read_set_manifest.json").write_text(json.dumps({
        "schema_version": "data_release_read_set/1.0",
        "trade_date": trade_date,
        "source_files": read_set,
        "read_set_sha256": read_set_sha,
    }), encoding="utf-8")
    (release_dir / "manifest.json").write_text(json.dumps({
        "schema_version": "data_release/2.0",
        "status": "DATA_READY",
        "trade_date": trade_date,
        "config_sha256": config_sha,
        "read_set_manifest": "read_set_manifest.json",
        "read_set_sha256": read_set_sha,
    }), encoding="utf-8")
    return release_dir


class _SyntheticMarketProvider:
    """In-memory MarketDataProvider for unmocked Day-1 / Day-2 daily workflow tests."""

    def __init__(self, data_root: Path) -> None:
        self.data_root = data_root
        self._dates = pd.to_datetime(["2026-09-07", "2026-09-08", "2026-09-09", "2026-09-10"])
        self._codes = ["sh.600001", "sz.000001"]

    def universe(self, pool: str, as_of: str | None = None) -> list[str]:
        return list(self._codes)

    def universe_history(self, pool: str, start: str | None = None, end: str | None = None) -> pd.DataFrame:
        return pd.DataFrame([
            {"snapshot_date": pd.Timestamp("2026-09-01"), "stock_code": code, "weight": 0.5}
            for code in self._codes
        ])

    def read(self, dataset_id: str, request) -> pd.DataFrame:
        codes = list(request.stock_codes) if request.stock_codes else list(self._codes)
        start = pd.Timestamp(request.start) if request.start else self._dates.min()
        end = pd.Timestamp(request.end) if request.end else self._dates.max()
        dates = [d for d in self._dates if start <= d <= end]
        if dataset_id in {"trade_cal", "trade_calendar"}:
            return pd.DataFrame({"trade_date": self._dates, "is_open": [1] * len(self._dates)})
        if dataset_id == "stock_daily":
            rows = []
            for d_idx, d in enumerate(dates):
                for c_idx, code in enumerate(codes):
                    px = 10.0 + d_idx * 0.5 + c_idx
                    rows.append({
                        "stock_code": code, "trade_date": d,
                        "open": px, "high": px * 1.02, "low": px * 0.98,
                        "close": px * 1.01, "vwap": px,
                        "volume_shares": 10_000_000.0, "amount_cny": 100_000_000.0,
                        "is_st_static": False,
                    })
            return pd.DataFrame(rows)
        if dataset_id == "stk_limit":
            rows = []
            for d_idx, d in enumerate(dates):
                for c_idx, code in enumerate(codes):
                    px = 10.0 + d_idx * 0.5 + c_idx
                    rows.append({
                        "stock_code": code, "trade_date": d,
                        "up_limit": px * 1.10, "down_limit": px * 0.90,
                    })
            return pd.DataFrame(rows)
        if dataset_id == "st_flags_pit":
            return pd.DataFrame([
                {"stock_code": code, "trade_date": d, "is_st_pit": False}
                for d in dates for code in codes
            ])
        if dataset_id == "industry_pit":
            return pd.DataFrame([
                {
                    "stock_code": code,
                    "trade_date": d,
                    "industry_l2": "bank" if code.startswith("sh.") else "tech",
                }
                for d in dates for code in codes
            ])
        if dataset_id == "daily_basic":
            return pd.DataFrame([
                {
                    "stock_code": code, "trade_date": d,
                    "circ_mv_cny": 5e9, "turnover_rate_f_pct": 1.5,
                }
                for d in dates for code in codes
            ])
        if dataset_id == "fina_indicator":
            return pd.DataFrame([
                {
                    "stock_code": code,
                    "pub_date": pd.Timestamp("2026-08-15"),
                    "stat_date": pd.Timestamp("2026-06-30"),
                    "roe_waa": 0.12, "ocf_to_profit": 1.1,
                }
                for code in codes
            ])
        if dataset_id == "universe_csi1000_pit":
            return self.universe_history("csi1000")
        return pd.DataFrame()

    def known_at(self, dataset_ids, signal_dates) -> pd.Series:
        return pd.to_datetime(signal_dates).map(
            lambda d: f"{pd.Timestamp(d).date().isoformat()}T18:00:00+08:00"
        )

    def snapshot(self) -> dict[str, object]:
        return {"provider_id": "synthetic_daily_test", "source_files": [], "snapshot_sha256": "0" * 64}


def test_unified_daily_unmocked_two_days_with_fpe_rebalance(tmp_path: Path, monkeypatch) -> None:
    """Exercise the real unified daily pipeline across Day 1 and Day 2 with FPE de-allocation."""
    state = tmp_path / "state"
    data_root = tmp_path / "data"
    cal_path = data_root / "tushare" / "trade_cal" / "all.parquet"
    cal_path.parent.mkdir(parents=True)
    # Intentionally unsorted with duplicate rows to verify catch-up sorting/dedup too.
    pd.DataFrame({
        "trade_date": ["2026-09-10", "2026-09-09", "2026-09-08", "2026-09-08", "2026-09-07"],
        "is_open": [1, 1, 1, 1, 1],
    }).to_parquet(cal_path, index=False)

    monkeypatch.setenv("SAA_STATE_ROOT", str(state))
    monkeypatch.setenv("SAA_DATA_ROOT", str(data_root))

    card_path = (
        PROJECT_ROOT
        / "extensions/src/short_alpha_admission_extensions/resources/strategy_cards/micro_cap_core_v2.yaml"
    )
    assert card_path.is_file()

    def fake_builder(_root, _start, end, *, data_provider=None):
        sig_date = pd.Timestamp(end)
        raw = pd.DataFrame([{
            "signal_date": sig_date,
            "stock_code": "sh.600001",
            "target_weight": 0.15,
            "known_at": f"{sig_date.date().isoformat()}T18:00:00+08:00",
        }])
        return normalise_signals(
            raw, "micro_cap_core_v2", "v2", 5, "window", "test", "synthetic", entry_model="next_vwap",
        ), pd.DataFrame()

    from short_alpha_admission.plugins.registry import resolve_registry as real_resolve_registry

    real_spec = real_resolve_registry(PROJECT_ROOT, ["micro_cap_core_v2"])[0]
    spec = replace(real_spec, builder=fake_builder)
    provider = _SyntheticMarketProvider(data_root)
    base_runtime = ConfigCatalog.run_config("unified_portfolio_v1", project_root=PROJECT_ROOT)
    # Keep a compact 1-strategy unified roster with allocation=0.0 (just like unified_portfolio_v1).
    single_row = next(row for row in base_runtime.allocations if row.strategy_id == "micro_cap_core_v2")
    base_runtime = replace(
        base_runtime,
        start="2026-09-07",
        end=None,
        data=replace(base_runtime.data, root=str(data_root)),
        allocations=(single_row,),
    )
    base_sha = config_sha256(base_runtime)

    app = default_app_config(PROJECT_ROOT)
    app = replace(
        app,
        paths=replace(app.paths, data_root=data_root, state_root=state),
        daily=replace(app.daily, catch_up=False, generate_review=True),
    )

    monkeypatch.setattr("short_alpha_admission.workflows.daily._runtime", lambda _pid, _app: base_runtime)
    monkeypatch.setattr("short_alpha_admission.paper.main.resolve_registry", lambda _root, _ids=None: [spec])
    monkeypatch.setattr("short_alpha_admission.paper.book.resolve_registry", lambda _root, _ids=None: [spec])
    monkeypatch.setattr(
        "short_alpha_admission.paper.main.local_provider_from_config",
        lambda *_args, **_kwargs: provider,
    )
    monkeypatch.setattr(
        "short_alpha_admission.workflows.regime.local_provider_from_config",
        lambda *_args, **_kwargs: provider,
    )

    def fake_refresh(*, date: str, profile_ids: list[str], app):
        receipt_path = data_root / "tushare" / "fina_indicator_refresh_receipt.json"
        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        receipt_path.write_text(json.dumps({
            "status": "PASS",
            "complete": True,
            "observed_at": f"{date}T18:00:00+08:00",
        }), encoding="utf-8")
        _write_data_ready_release(PROJECT_ROOT, date, base_sha)
        return {"status": "COMPLETE", "trade_date": date, "profiles": {pid: {"status": "DATA_READY"} for pid in profile_ids}}

    monkeypatch.setattr("short_alpha_admission.workflows.daily.run_refresh", fake_refresh)

    policy_sha = "b" * 64
    rel1, app1 = _make_release(
        tmp_path, name="day1", decision_char="a", policy_sha=policy_sha,
        allocations=[{
            "strategy_id": "micro_cap_core_v2", "version": "v2",
            "allocation": 0.10, "selected": True,
        }],
        cash_weight=0.90,
    )

    # Day 1: Real daily -> portfolio_contract -> refresh -> regime -> ensure_python_book -> run_paper_daily -> review
    m1_path = run_one_day(
        app, "2026-09-08", {"schema_version": "config_sources/1.0"},
        portfolio_release_path=rel1, portfolio_approval_path=app1,
    )
    m1 = json.loads(m1_path.read_text(encoding="utf-8"))
    assert m1["status"] == "COMPLETE", f"Day 1 failed: {m1['errors']}"
    assert daily_exit_code(m1_path) == 0
    review1 = json.loads(
        (state / "short_alpha_review/reviews/daily/trade_date=2026-09-08/review.json").read_text(encoding="utf-8")
    )
    assert review1["daily_manifest"] == str(m1_path)

    # Day 2: New FPE release ID under the SAME policy_sha256, de-allocating micro_cap_core_v2 to 0.0.
    rel2, app2 = _make_release(
        tmp_path, name="day2", decision_char="c", policy_sha=policy_sha,
        allocations=[], cash_weight=1.0,
    )
    m2_path = run_one_day(
        app, "2026-09-09", {"schema_version": "config_sources/1.0"},
        portfolio_release_path=rel2, portfolio_approval_path=app2,
    )
    m2 = json.loads(m2_path.read_text(encoding="utf-8"))
    assert m2["status"] == "COMPLETE", f"Day 2 failed: {m2['errors']}"

    session2 = state / "short_alpha_review/paper/unified_portfolio_v1/sessions/trade_date=2026-09-09"
    session2_manifest = json.loads((session2 / "manifest.json").read_text(encoding="utf-8"))
    assert session2_manifest["created_at"]
    fills2 = pd.read_parquet(session2 / "fills.parquet")
    assert not fills2.empty
    # Day 1 pending order must settle at Day 1's 0.10 allocation (1,000,000), NEVER 1.0 (10,000,000)!
    assert fills2["capital_base_cny"].iloc[0] == pytest.approx(1_000_000.0)
    # Winding-down open tranche must still attribute PnL to portfolio_daily_pnl.
    port_pnl2 = pd.read_parquet(session2 / "portfolio_daily_pnl.parquet")
    assert not port_pnl2.empty


def test_cross_day_open_holdings_cap_new_intents() -> None:
    existing = pd.DataFrame([{
        "stock_code": "000001.SZ", "portfolio_weight": 0.04, "industry": "bank",
    }])
    signals = pd.DataFrame([{
        "strategy_id": "a", "stock_code": "000001.SZ",
        "signal_date": "2026-09-09", "target_weight": 0.10, "industry": "bank",
    }])
    projected, summary = project_account_intents(
        signals, {"a": 0.5},
        max_total_weight=0.80, max_single_name_weight=0.05, max_industry_weight=0.25,
        existing_holdings=existing,
    )
    # Existing 0.04 + new feasible must not exceed 0.05 single-name cap.
    assert projected["feasible_portfolio_weight"].iloc[0] == pytest.approx(0.01)
    assert "SINGLE_NAME_CAP" in projected["risk_reason_codes"].iloc[0]
    assert summary["cash_weight"].iloc[0] == pytest.approx(0.95)


def test_accounting_t_plus_1_and_post_max_delay_resumption() -> None:
    # 1) hold_days=1 must not exit on entry_date (A-share T+1).
    exec_t1 = pd.DataFrame([{
        "strategy_id": "s", "strategy_version": "v1", "scenario_id": "base",
        "stock_code": "000001.SZ", "signal_date": pd.Timestamp("2024-01-01"),
        "entry_date": pd.Timestamp("2024-01-02"), "hold_days": 1, "can_enter": True,
        "filled_weight": 0.5, "requested_notional": 0.5, "filled_notional": 0.5,
        "entry_price": 10.0, "entry_cost": 0.0, "exit_cost": 0.0,
        "stop_loss_pct": 0.0, "trailing_stop_pct": 0.0,
    }])
    prices_t1 = pd.DataFrame({
        "stock_code": ["000001.SZ"] * 3,
        "trade_date": pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04"]),
        "close": [10.0, 10.5, 11.0], "volume": [100_000] * 3, "down_limit": [9.0] * 3,
    })
    _, ledger_t1 = daily_pnl(exec_t1, prices_t1)
    assert ledger_t1["exit_date"].iloc[0] == pd.Timestamp("2024-01-03")

    # 2) Stock suspended beyond max_exit_delay=1 must exit once trading resumes (no zombie tranche).
    dates = pd.date_range("2024-01-02", periods=6, freq="B")
    prices_zombie = pd.DataFrame({
        "stock_code": ["000001.SZ"] * 6,
        "trade_date": dates,
        "close": [10.0, 10.0, 10.0, 10.0, 10.5, 11.0],
        # Suspended on bars 1, 2, 3; resumes trading on bar 4.
        "volume": [100_000, 0, 0, 0, 100_000, 100_000],
        "down_limit": [9.0] * 6,
    })
    exec_zombie = exec_t1.assign(hold_days=2)
    _, ledger_zombie = daily_pnl(exec_zombie, prices_zombie, max_exit_delay=1)
    assert ledger_zombie["exit_status"].iloc[0] == "delayed_exit_after_max_delay"
    assert ledger_zombie["exit_date"].iloc[0] == dates[4]
    assert ledger_zombie["trade_date"].max() == dates[4]


def test_paper_exit_slippage_preserved_and_model_return_formula() -> None:
    executions = pd.DataFrame([{
        "entry_price": 100.0, "filled_shares": 100.0,
        "requested_shares": 100.0, "requested_notional": 10000.0,
        "filled_notional": 10000.0, "filled_weight": 0.01,
        "capital_base_cny": 100000.0, "entry_cost": 0.0006, "exit_cost": 0.0006,
        "side": "long", "can_enter": True,
    }])
    paper = _apply_paper_fill_price(executions, 5.0)
    assert paper.loc[0, "entry_cost"] == pytest.approx(0.000595)
    # Exit settles at unadjusted market close, so exit_cost must retain slippage.
    assert paper.loc[0, "exit_cost"] == pytest.approx(0.0006)
    # 1 + model_ret = (1 + paper_ret) * (paper_price / model_price)
    assert estimate_model_return(0.10, 100.0, 101.0) == pytest.approx(0.111)


def test_gate_board_computes_real_fpr_and_fnr() -> None:
    dates = pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"])
    daily = pd.DataFrame({
        "strategy_id": ["s"] * 4,
        "trade_date": dates,
        "net_return": [-0.01, 0.02, 0.03, -0.02],
    })
    signals = pd.DataFrame({
        "gate_id": ["g"] * 4, "gate_version": ["v1"] * 4, "target_strategy_id": ["s"] * 4,
        "trade_date": dates, "gate_on": [True, True, False, False], "gate_strength": [1.0] * 4,
    })
    board = gate_board(daily, signals, periods=[{"label": "all", "start": "2025-01-01", "end": "2025-12-31"}])
    # 1 of 2 gate_on days had return <= 0 -> FPR = 0.5; 1 of 2 gate_off days had return > 0 -> FNR = 0.5
    assert board.loc[0, "false_positive_rate"] == pytest.approx(0.5)
    assert board.loc[0, "false_negative_rate"] == pytest.approx(0.5)


def test_e5c_industry_neutralise_has_no_cross_date_lookahead() -> None:
    day1 = pd.DataFrame({
        "trade_date": pd.to_datetime(["2024-01-02"] * 3),
        "stock_code": ["a", "b", "c"],
        "industry_l2": ["tech"] * 3,
        "factor_x": [1.0, 2.0, 3.0],
    })
    day2_a = pd.DataFrame({
        "trade_date": pd.to_datetime(["2025-01-02"] * 3),
        "stock_code": ["a", "b", "c"],
        "industry_l2": ["tech"] * 3,
        "factor_x": [10.0, 20.0, 30.0],
    })
    day2_b = day2_a.assign(factor_x=[1000.0, -500.0, 2000.0])
    out_a = _industry_neutralise(pd.concat([day1, day2_a], ignore_index=True))
    out_b = _industry_neutralise(pd.concat([day1, day2_b], ignore_index=True))
    np.testing.assert_allclose(out_a.iloc[:3]["factor_x"].to_numpy(), out_b.iloc[:3]["factor_x"].to_numpy())


def test_load_universe_keeps_stocks_active_at_start_that_later_exit() -> None:
    class _HistProvider:
        def universe_history(self, pool, start, end):
            return pd.DataFrame([
                {"snapshot_date": "2023-12-15", "stock_code": "exiting_stock"},
                {"snapshot_date": "2023-12-15", "stock_code": "staying_stock"},
                {"snapshot_date": "2024-06-15", "stock_code": "staying_stock"},
                {"snapshot_date": "2024-06-15", "stock_code": "entering_stock"},
            ])

    codes, _ = load_universe(_HistProvider(), "csi1000", "2024-01-02", "2024-12-31")
    assert "exiting_stock" in codes
    assert "staying_stock" in codes
    assert "entering_stock" in codes


def test_rolling_ic_vol_tiers_reach_deep_reductions_and_lhb_triple_day_is_causal() -> None:
    dates = pd.date_range("2024-01-02", periods=60, freq="B")
    # Low vol for 40 days then extreme spike so trailing vol hits >=95th percentile.
    rets = pd.Series([0.001 * (1 if i % 2 == 0 else -1) for i in range(40)] + [0.08 * (1 if i % 2 == 0 else -1) for i in range(20)], index=dates)
    mults = _volatility_risk_control(rets, list(dates))
    assert min(mults.values()) == pytest.approx(0.25)

    events = pd.DataFrame({
        "stock_code": ["a", "a", "a", "a"],
        "trade_date": pd.to_datetime(["2024-01-02", "2024-06-01", "2024-06-02", "2024-06-03"]),
    })
    kept = _apply_composite_filter(events, "triple_day", {"min_consecutive": 3})
    assert kept["trade_date"].tolist() == [pd.Timestamp("2024-06-03")]


def test_pit_validate_known_at_respects_china_market_timezone() -> None:
    signals = pd.DataFrame([{
        "strategy_id": "s", "strategy_version": "v1",
        "signal_date": pd.Timestamp("2026-09-08"),
        "stock_code": "sh.600001",
        "known_at": "2026-09-08T07:30:00+08:00",
    }])
    assert validate_known_at(signals).empty


def test_profile_requirements_resolves_enabled_unified_strategies() -> None:
    runtime = ConfigCatalog.run_config("unified_portfolio_v1", project_root=PROJECT_ROOT)
    _, specs, cards = profile_requirements(PROJECT_ROOT, runtime)
    assert len(specs) > 0
    assert len(cards) == len(specs)


def test_simulator_respects_block_entry_limit_locked_false_and_rejects_zero_price() -> None:
    signals = pd.DataFrame([{
        "strategy_id": "s", "strategy_version": "v1", "signal_date": pd.Timestamp("2024-01-02"),
        "stock_code": "000001.SZ", "target_weight": 0.5, "hold_days": 2, "side": "long",
        "known_at": "2024-01-02T18:00:00+08:00",
    }])
    prices = pd.DataFrame([
        {
            "stock_code": "000001.SZ", "trade_date": pd.Timestamp("2024-01-02"),
            "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.0, "vwap": 10.0,
            "volume": 1_000_000.0, "amount_cny": 50_000_000.0, "up_limit": 11.0, "down_limit": 9.0,
            "is_st_static": False,
        },
        {
            "stock_code": "000001.SZ", "trade_date": pd.Timestamp("2024-01-03"),
            "open": 11.0, "high": 11.0, "low": 10.2, "close": 10.5, "vwap": 10.5,
            "volume": 1_000_000.0, "amount_cny": 50_000_000.0, "up_limit": 11.0, "down_limit": 9.0,
            "is_st_static": False,
        },
    ])
    out = apply_execution(signals, prices, ExecutionConfig(
        entry_model="next_vwap", min_amount_cny=1.0, max_open_gap=0.15, block_entry_limit_locked=False,
    ))
    assert bool(out.loc[0, "can_enter"]) is True

    prices_zero = prices.copy()
    prices_zero.loc[1, "vwap"] = 0.0
    out_zero = apply_execution(signals, prices_zero, ExecutionConfig(
        entry_model="next_vwap", min_amount_cny=1.0, max_open_gap=0.15,
    ))
    assert bool(out_zero.loc[0, "can_enter"]) is False
    assert out_zero.loc[0, "reject_reason"] == "PRICE_MISSING"


def test_run_daily_catchup_sorts_and_deduplicates_trade_cal(tmp_path: Path, monkeypatch) -> None:
    state = tmp_path / "state"
    data_root = tmp_path / "data"
    cal = data_root / "tushare" / "trade_cal" / "all.parquet"
    cal.parent.mkdir(parents=True)
    pd.DataFrame({
        "trade_date": ["2026-09-10", "2026-09-09", "2026-09-09", "2026-09-08"],
        "is_open": [1, 1, 1, 1],
    }).to_parquet(cal, index=False)
    monkeypatch.setenv("SAA_STATE_ROOT", str(state))
    prev_manifest = state / "short_alpha_review/daily/trade_date=2026-09-08/manifest.json"
    prev_manifest.parent.mkdir(parents=True)
    prev_manifest.write_text(json.dumps({"status": "COMPLETE", "trade_date": "2026-09-08"}), encoding="utf-8")

    app = default_app_config(tmp_path)
    app = replace(app, paths=replace(app.paths, data_root=data_root, state_root=state))
    visited: list[str] = []

    def fake_one_day(_app, trade_date, _sources, **_kwargs):
        visited.append(trade_date)
        p = state / "short_alpha_review/daily" / f"trade_date={trade_date}" / "manifest.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"status": "COMPLETE", "trade_date": trade_date}), encoding="utf-8")
        return p

    monkeypatch.setattr("short_alpha_admission.workflows.daily.run_one_day", fake_one_day)
    run_daily(
        app, "2026-09-10", {},
        portfolio_release_path=tmp_path / "r.json", portfolio_approval_path=tmp_path / "a.json",
    )
    assert visited == ["2026-09-09", "2026-09-10"]


def test_catalog_accepts_normalized_lhb_and_monthly_csi1000_pit(tmp_path: Path) -> None:
    from short_alpha_admission.data.catalog import snapshot_sources

    lhb_dir = tmp_path / "data" / "daily_refresh" / "lhb_detail_summary"
    lhb_dir.mkdir(parents=True)
    pd.DataFrame({
        "stock_code": ["000001.SZ"],
        "trade_date": pd.to_datetime(["2026-12-02"]),
        "net_buy_cny": [1_000_000.0],
    }).to_parquet(lhb_dir / "trade_date=2026-12-02.parquet", index=False)

    pit_path = tmp_path / "data" / "tushare" / "index_weight" / "csi1000_pit.parquet"
    pit_path.parent.mkdir(parents=True)
    pd.DataFrame({
        "snapshot_date": pd.to_datetime(["2026-11-30"]),
        "stock_code": ["000001.SZ"],
        "weight": [0.1],
    }).to_parquet(pit_path, index=False)

    class _Card:
        data_sources = [
            {"logical_name": "lhb_detail_summary", "known_at": "T_after_close_assumed"},
            {"logical_name": "universe.csi1000_pit", "known_at": "T_after_close"},
        ]

    class _Provider:
        carry_forward_sources = {"lhb_detail_summary", "universe.csi1000_pit"}

        def source_files(self, name: str):
            return [lhb_dir / "trade_date=2026-12-02.parquet"] if name == "lhb_detail_summary" else [pit_path]

        def source_required_columns(self, name: str):
            return {"上榜日", "代码"} if name == "lhb_detail_summary" else {"snapshot_date", "stock_code", "weight"}

        def published_at(self, _name: str):
            return None

    snaps = {s.logical_name: s for s in snapshot_sources(tmp_path, [_Card()], "2026-12-02", "2026-12-02", provider=_Provider())}
    assert snaps["lhb_detail_summary"].status == "WARN"
    assert not any(issue.startswith("missing_column:") for issue in snaps["lhb_detail_summary"].issues)
    assert snaps["universe.csi1000_pit"].status == "WARN"
    assert "pit_publish_timestamp_unavailable" in snaps["universe.csi1000_pit"].issues


def test_run_due_session_passes_enabled_runtime_roster(tmp_path: Path, monkeypatch) -> None:
    from short_alpha_admission.plugins.configs import run_config
    from short_alpha_admission.workflows.paper import run_due_session

    captured: dict[str, object] = {}

    def fake_run_paper_daily(**kwargs):
        captured.update(kwargs)
        return tmp_path / "session"

    monkeypatch.setattr("short_alpha_admission.workflows.paper.run_paper_daily", fake_run_paper_daily)
    app = default_app_config(tmp_path)
    cfg = run_config("unified_portfolio_v1", project_root=PROJECT_ROOT)
    subset = tuple(
        replace(row, enabled=(row.strategy_id == "small_cap_div_lowvol"))
        for row in cfg.allocations
        if row.strategy_id in {"small_cap_div_lowvol", "limit_up_leader_v1"}
    )
    runtime = replace(cfg, allocations=subset)
    run_due_session(
        project_root=PROJECT_ROOT, app=app, runtime=runtime,
        profile_id=app.daily.portfolio_profile, book_id="smoke_book",
        trade_date="2026-12-02", activation_policy={},
    )
    assert captured["strategy_ids"] == ["small_cap_div_lowvol"]


def test_audit_regressions_release_similarity_family_and_card_sources(tmp_path: Path) -> None:
    from short_alpha_admission.config.card_loader import load_card
    from short_alpha_admission.contracts.portfolio_release import (
        build_strategy_budget_release,
        load_portfolio_release,
    )
    from short_alpha_admission.plugins.registry import build_registry
    from short_alpha_admission.workflows.integration import add_alpha_similarity_board

    # 1. Sub-5e-7 weight must round to 0.0 with selected=False and round-trip cleanly
    rel_payload = build_strategy_budget_release(
        allocations={"alpha": 1e-7, "beta": 0.25},
        valid_from="2026-12-01",
    )
    rel_path = tmp_path / "release.json"
    rel_path.write_text(json.dumps(rel_payload), encoding="utf-8")
    loaded = load_portfolio_release(rel_path, as_of="2026-12-02")
    by_id = {item["strategy_id"]: item for item in loaded.allocations}
    assert by_id["alpha"]["allocation"] == 0.0
    assert by_id["alpha"]["selected"] is False
    assert by_id["beta"]["allocation"] == pytest.approx(0.25)

    # 2. Total > 1.0 after 6-decimal rounding (1.000001) must fail closed
    with pytest.raises(ValueError, match="exceeds 1.0"):
        build_strategy_budget_release(
            allocations={"a": 0.333334, "b": 0.333334, "c": 0.333333},
            valid_from="2026-12-01",
        )

    # 3. add_alpha_similarity_board reads admission staging/strategies/*/signal_board.parquet with score
    staging = tmp_path / "staging"
    stocks = [f"sh.6000{i:02d}" for i in range(10)]
    for sid, scores in [("s1", list(range(1, 11))), ("s2", [x + 0.1 for x in range(1, 11)])]:
        sdir = staging / "strategies" / sid
        sdir.mkdir(parents=True)
        pd.DataFrame({
            "strategy_id": [sid] * 10,
            "signal_date": pd.to_datetime(["2026-12-01"] * 10),
            "stock_code": stocks,
            "score": scores,
        }).to_parquet(sdir / "signal_board.parquet", index=False)
    add_alpha_similarity_board(staging, daily=None, specs=[], provider=None, config=None, holdings=None)
    board_path = staging / "review_alpha_similarity_board.csv"
    assert board_path.is_file()
    board = pd.read_csv(board_path)
    assert not board.empty
    assert pd.notna(board["mean_rank_corr"].iloc[0])
    assert board["mean_rank_corr"].iloc[0] > 0.99

    # 4. structure_repair and structure_repair_d15 share the same family metadata
    reg = build_registry(PROJECT_ROOT)
    assert reg["structure_repair"].metadata["family"] == reg["structure_repair_d15"].metadata["family"] == "moneyflow_repair"

    # 5. regime_continuous_allocation_v1 card declares mandatory price/benchmark/daily_basic
    # and marks its optional fina_indicator overlay with optional: true so it never blocks preflight
    rc_card = load_card(reg["regime_continuous_allocation_v1"].card_path)
    mandatory_sources = {
        str(src.get("logical_name")) for src in rc_card.data_sources if not src.get("optional", False)
    }
    optional_sources = {
        str(src.get("logical_name")) for src in rc_card.data_sources if src.get("optional", False)
    }
    assert {"stock_daily", "benchmark_csi1000", "daily_basic"}.issubset(mandatory_sources)
    assert "fina_indicator" not in mandatory_sources
    assert "fina_indicator" in optional_sources


def test_regime_continuous_allocation_resets_held_across_zero_exposure_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Going to 0.0 exposure (full cash) must clear rank-buffer held state on re-entry."""
    from short_alpha_admission_extensions.strategies import regime_continuous_allocation as rca

    dates = pd.bdate_range("2025-01-02", periods=60)
    codes = ["sh.600001", "sh.600002", "sh.600003", "sh.600004"]
    rows = []
    # Smooth trend paths:
    # - sh.600001 & sh.600004 rise steadily through d[-3], then become choppy/flat
    # - sh.600002 & sh.600003 are choppy early, then rise smoothly so they are strict top-2 on d[-1]
    for i, dt in enumerate(dates):
        for j, code in enumerate(codes):
            if code in {"sh.600001", "sh.600004"}:
                if i <= len(dates) - 3:
                    close = 10.0 * (1.008 ** i)
                else:
                    close = 10.0 * (1.008 ** (len(dates) - 3)) * (0.90 if i == len(dates) - 2 else 0.85)
            else:
                if i < 30:
                    close = 10.0 * (1.0 + 0.04 * (1 if i % 2 == 0 else -1))
                else:
                    # A 1% day-to-day wiggle stays inside the 20-day window, so
                    # these names keep a real volatility gap versus the smooth
                    # compounders. A pure geometric series has std around 1e-16,
                    # and pandas 2.3 / 3.1 do not rank that noise the same way.
                    close = 10.0 * (1.004 ** (i - 30)) * (1.01 if i % 2 == 0 else 0.99)
            rows.append({
                "stock_code": code, "trade_date": dt, "open": close,
                "high": close, "low": close, "close": close,
                "volume": 1e6, "amount_cny": 5e7, "vwap": close,
            })
    stock_df = pd.DataFrame(rows)
    basic_df = stock_df[["stock_code", "trade_date"]].assign(turnover_rate_f_pct=2.0)
    bm_df = pd.DataFrame({"trade_date": dates, "close": 5000.0 + np.arange(len(dates))})
    uh_df = pd.DataFrame({"snapshot_date": [dates[0]] * len(codes), "stock_code": codes})

    class _StubProv:
        def universe(self, pool, as_of=None):
            return list(codes)

        def universe_history(self, pool, start, end=None):
            return uh_df.copy()

        def read(self, dataset_id, request):
            if dataset_id == "stock_daily":
                return stock_df.copy()
            if dataset_id == "daily_basic":
                return basic_df.copy()
            if dataset_id == "benchmark_csi1000":
                return bm_df.copy()
            if dataset_id == "fina_indicator":
                raise ValueError("missing fina")
            raise KeyError(dataset_id)

        def known_at(self, _sources, s):
            return pd.to_datetime(s).dt.tz_localize("Asia/Shanghai") + pd.Timedelta(hours=16)

    d_active1, d_cash, d_active2 = dates[-3], dates[-2], dates[-1]
    exp_df = pd.DataFrame({
        "trade_date": [d_active1, d_cash, d_active2],
        "exposure_scale": [1.0, 0.0, 1.0],
        "votes": [3, 0, 3],
    })
    monkeypatch.setattr(rca, "compute_continuous_exposure", lambda *_a, **_kw: exp_df)

    sig, _ = rca.build_regime_continuous_allocation(
        tmp_path,
        d_active1.strftime("%Y-%m-%d"),
        d_active2.strftime("%Y-%m-%d"),
        top_n=2,
        exit_rank=4,
        data_provider=_StubProv(),
    )
    sig_dates = set(pd.to_datetime(sig["signal_date"]))
    assert d_cash not in sig_dates
    assert d_active1 in sig_dates and d_active2 in sig_dates
    d1_codes = set(sig.loc[pd.to_datetime(sig["signal_date"]) == d_active1, "stock_code"])
    d2_codes = set(sig.loc[pd.to_datetime(sig["signal_date"]) == d_active2, "stock_code"])
    assert d1_codes == {"sh.600001", "sh.600004"}
    # Because exit_rank=4 covers all 4 stocks, without cash-window reset d2_codes would stay {600001, 600004}.
    # With the fix, d_cash clears held state so d_active2 picks fresh top-2 {600002, 600003}.
    assert d2_codes == {"sh.600002", "sh.600003"}
