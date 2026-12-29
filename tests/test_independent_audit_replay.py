"""Tests for independent shadow ledger, order-type pre-open timing, and G0-G2 pilot audit."""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest

from short_alpha_admission_extensions.research.paper_review.evidence import (
    FILES,
    Session,
    is_preopen_eligible,
    local,
    phase_for_order_model,
)
from short_alpha_admission_extensions.research.paper_review.pilot_audit import (
    main as pilot_audit_main,
)
from short_alpha_admission_extensions.research.paper_review.replay import (
    Case,
    arrivals,
    replay,
)
from short_alpha_admission_extensions.research.paper_review.shadow_ledger import (
    ShadowConfig,
    calc_external_fee,
    lot_size_for_symbol,
    recalculate_recorded_book_independent,
    round_buy_shares,
    simulate_shadow_ledger,
)


def test_shadow_ledger_has_zero_production_accounting_imports() -> None:
    """Enforce strict independence: shadow_ledger must never import tested accounting/execution."""
    src_path = (
        Path(__file__).resolve().parents[1]
        / "extensions/src/short_alpha_admission_extensions/research/paper_review/shadow_ledger.py"
    )
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    forbidden_prefixes = (
        "short_alpha_admission.paper",
        "short_alpha_admission.execution",
    )
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(forbidden_prefixes), alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(forbidden_prefixes), node.module


def test_order_type_preopen_cutoffs() -> None:
    entry = pd.Timestamp("2026-12-21")
    # next_open: 09:25:00 Shanghai cutoff
    assert phase_for_order_model("2026-12-21T09:24:59+08:00", entry, "next_open") == "before_open"
    assert is_preopen_eligible("2026-12-21T09:24:59+08:00", entry, "next_open")
    assert phase_for_order_model("2026-12-21T09:25:00+08:00", entry, "next_open") == "after_open_auction_cutoff"
    assert not is_preopen_eligible("2026-12-21T09:26:00+08:00", entry, "next_open")
    assert phase_for_order_model("2026-12-21T09:30:00+08:00", entry, "next_open") == "intraday"
    assert phase_for_order_model("2026-12-21T15:00:00+08:00", entry, "next_open") == "after_close"

    # next_vwap: 09:30:00 Shanghai cutoff
    assert phase_for_order_model("2026-12-21T09:26:00+08:00", entry, "next_vwap") == "before_open"
    assert is_preopen_eligible("2026-12-21T09:29:59+08:00", entry, "next_vwap")
    assert phase_for_order_model("2026-12-21T09:30:00+08:00", entry, "next_vwap") == "intraday"
    assert phase_for_order_model(None, entry, "next_open") == "unknown"


def test_shadow_ledger_covers_rounding_fees_cash_gates_blocked_sell_and_recovery() -> None:
    days = [pd.Timestamp(d) for d in ("2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22")]
    assert lot_size_for_symbol("sh.600000") == 100
    assert lot_size_for_symbol("sh.688001") == 200
    assert round_buy_shares(250, "sh.600000") == 200
    assert round_buy_shares(350, "sh.688001") == 200
    assert round_buy_shares(150, "sh.688001") == 0

    # Min commission floor & sell stamp duty
    assert calc_external_fee(1000.0, "BUY", one_way_cost=0.0015, min_commission_cny=5.0, sell_stamp_duty_rate=0.0005) == 5.0
    assert calc_external_fee(10000.0, "BUY", one_way_cost=0.0015, min_commission_cny=5.0, sell_stamp_duty_rate=0.0005) == pytest.approx(15.0)
    assert calc_external_fee(10000.0, "SELL", one_way_cost=0.0015, min_commission_cny=5.0, sell_stamp_duty_rate=0.0005) == pytest.approx(20.0)

    bars = pd.DataFrame([
        # Day 0 (2026-12-16): Buy sh.600000 (normal), sh.688001 (STAR 200 lot), sh.600001 (limit-up), sh.600002 (suspended)
        dict(trade_date=days[0], stock_code="sh.600000", open=10.0, vwap=10.0, close=10.0, volume=1e6, up_limit=11.0, down_limit=9.0),
        dict(trade_date=days[0], stock_code="sh.688001", open=20.0, vwap=20.0, close=20.0, volume=1e6, up_limit=24.0, down_limit=16.0),
        dict(trade_date=days[0], stock_code="sh.600001", open=11.0, vwap=11.0, close=11.0, volume=1e6, up_limit=11.0, down_limit=9.0),
        dict(trade_date=days[0], stock_code="sh.600002", open=10.0, vwap=10.0, close=10.0, volume=0.0, up_limit=11.0, down_limit=9.0),
        # Day 1 (2026-12-17): sh.600000 limit-down locked (sell blocked!), sh.688001 suspended (sell blocked!)
        dict(trade_date=days[1], stock_code="sh.600000", open=9.0, vwap=9.0, close=9.0, volume=1e5, up_limit=11.0, down_limit=9.0),
        dict(trade_date=days[1], stock_code="sh.688001", open=20.0, vwap=20.0, close=20.0, volume=0.0, up_limit=24.0, down_limit=16.0),
        dict(trade_date=days[1], stock_code="sh.600003", open=10.0, vwap=10.0, close=10.0, volume=1e6, up_limit=11.0, down_limit=9.0),
        # Day 2 (2026-12-18): Both recover! Blocked sells auto-execute and release cash
        dict(trade_date=days[2], stock_code="sh.600000", open=9.5, vwap=9.5, close=9.5, volume=1e6, up_limit=9.9, down_limit=8.1),
        dict(trade_date=days[2], stock_code="sh.688001", open=21.0, vwap=21.0, close=21.0, volume=1e6, up_limit=24.0, down_limit=16.0),
    ])

    orders = {
        days[0]: [
            dict(stock_code="sh.600000", action="BUY", shares=1050, strategy_id="s1"),  # floored to 1000
            dict(stock_code="sh.688001", action="BUY", shares=250, strategy_id="s1"),   # floored to 200
            dict(stock_code="sh.600001", action="BUY", shares=100, strategy_id="s1"),   # LIMIT_UP_LOCKED
            dict(stock_code="sh.600002", action="BUY", shares=100, strategy_id="s1"),   # SUSPENDED
            # Attempt same-day T+1 sell of sh.600000 -> rejected T_PLUS_1_LOCKED
        ],
        days[1]: [
            dict(stock_code="sh.600000", action="SELL", shares=1000, strategy_id="s1"),  # LIMIT_DOWN_LOCKED
            dict(stock_code="sh.688001", action="SELL", shares=200, strategy_id="s1"),   # SUSPENDED
            # Try buying 1000 shares of sh.600003 with only ~5,972 CNY cash left (blocked sells must NOT release cash!)
            dict(stock_code="sh.600003", action="BUY", shares=1000, strategy_id="s1"),
        ],
    }

    cfg = ShadowConfig(
        entry_model="next_vwap",
        one_way_cost=0.0015,
        min_commission_cny=5.0,
        sell_stamp_duty_rate=0.0005,
        fixed_slippage_bps=5.0,
    )
    res = simulate_shadow_ledger(orders, bars, days[:3], initial_cash=20000.0, config=cfg)
    fills = pd.DataFrame(res["fills"])
    daily = pd.DataFrame(res["daily"])

    # Day 0 checks: 1000 sh.600000, 200 sh.688001 filled; limit-up & suspended rejected
    d0 = fills[fills["trade_date"] == days[0]]
    assert int(d0.loc[d0["stock_code"] == "sh.600000", "filled_shares"].iloc[0]) == 1000
    assert int(d0.loc[d0["stock_code"] == "sh.688001", "filled_shares"].iloc[0]) == 200
    assert d0.loc[d0["stock_code"] == "sh.600001", "reject_reason"].iloc[0] == "LIMIT_UP_LOCKED"
    assert d0.loc[d0["stock_code"] == "sh.600002", "reject_reason"].iloc[0] == "SUSPENDED"

    # Day 1 checks: both sells blocked, cash NOT released early -> sh.600003 downsized to 500 shares (not 1000!)
    d1 = fills[fills["trade_date"] == days[1]]
    assert d1.loc[d1["stock_code"] == "sh.600000", "reject_reason"].iloc[0] == "LIMIT_DOWN_LOCKED"
    assert d1.loc[d1["stock_code"] == "sh.688001", "reject_reason"].iloc[0] == "SUSPENDED"
    assert int(d1.loc[d1["stock_code"] == "sh.600003", "filled_shares"].iloc[0]) == 500
    assert int(daily.iloc[1]["pending_blocked_sells"]) == 2
    assert daily.iloc[1]["cash_cny"] >= 0.0

    # Day 2 checks: both blocked sells automatically recovered & filled, cash released!
    d2 = fills[fills["trade_date"] == days[2]]
    assert set(d2.loc[d2["execution_status"] == "FILLED", "stock_code"]) == {"sh.600000", "sh.688001"}
    assert d2["carried_from_prior_block"].all()
    assert int(daily.iloc[2]["pending_blocked_sells"]) == 0
    assert daily.iloc[2]["cash_cny"] > daily.iloc[1]["cash_cny"] + 13000.0

    # Accounting identity holds every day
    for _, row in daily.iterrows():
        assert row["cash_cny"] + row["holdings_mv_cny"] == pytest.approx(row["equity_cny"], abs=1e-9)
        assert row["equity_cny"] / row["opening_equity_cny"] - 1.0 == pytest.approx(row["net_return"], abs=1e-12)


def _make_two_strategy_book(tmp_path: Path, *, entry_model: str = "next_vwap", tamper_day1_cash: bool = False):
    days = pd.bdate_range("2026-12-16", periods=3)
    cfg = dict(
        primary_scenario="s1",
        scenarios=[dict(scenario_id="s1", entry_model=entry_model, one_way_cost=0.0015, min_commission_cny=5.0, min_amount_cny=1e6)],
        block_st=True,
        block_suspended=True,
        block_limit_locked=True,
        block_b_share=True,
        block_star_board=False,
        portfolio_risk=dict(max_single_name_weight=0.5, max_total_weight=0.9),
        allocations=[
            dict(strategy_id="csi300_low_beta_buf_v1", allocation=0.25),   # research_only
            dict(strategy_id="csi500_ind_pv_val_20d_v1", allocation=0.15), # eligible
        ],
    )
    sessions = []
    # Day 0: plan buys for both strategies
    plan0 = pd.DataFrame([
        dict(
            strategy_id="csi300_low_beta_buf_v1", stock_code="sh.600000", strategy_version="v1",
            feasible_portfolio_weight=0.1, industry="bank", hold_days=5, capital_base_cny=25000.0,
            signal_date=days[0], planned_entry_date=days[1], tranche_id="ro-1", strategy_allocation=0.25,
            known_at="2026-12-16T20:00:00+08:00", decision_at="2026-12-16T20:00:00+08:00",
            source_artifact="qdata:stock_daily", source_fingerprint="abc123",
        ),
        dict(
            strategy_id="csi500_ind_pv_val_20d_v1", stock_code="sh.600595", strategy_version="v1",
            feasible_portfolio_weight=0.1, industry="metal", hold_days=5, capital_base_cny=15000.0,
            signal_date=days[0], planned_entry_date=days[1], tranche_id="el-1", strategy_allocation=0.15,
            known_at="2026-12-16T20:00:00+08:00", decision_at="2026-12-16T20:00:00+08:00",
            source_artifact="qdata:stock_daily", source_fingerprint="abc123",
        ),
    ])
    # Day 1 fills: 1000 shares each @ model=10.0, fill=10.005, notional=10005.0, fee=15.0075
    px = 10.005
    notional = 1000 * px
    fee = notional * 0.0015
    fills1 = pd.DataFrame([
        dict(
            strategy_id="__account__", strategy_version="v1", stock_code="sh.600000",
            signal_date=days[0], scheduled_entry_date=days[1], entry_date=days[1],
            action="BUY", requested_shares=1000, filled_shares=1000, internal_shares=0,
            model_entry_price=10.0, paper_fill_price=px, filled_notional=notional,
            requested_notional=10000.0, fill_ratio=1.0, slippage_bps=10.0,
            strategy_allocations=json.dumps([dict(action="BUY", strategy_id="csi300_low_beta_buf_v1", tranche_id="ro-1", shares=1000, internal_shares=0, fee_cny=fee)]),
            fee_cny=fee, can_enter=True, reject_reason="", execution_status="FILLED",
        ),
        dict(
            strategy_id="__account__", strategy_version="v1", stock_code="sh.600595",
            signal_date=days[0], scheduled_entry_date=days[1], entry_date=days[1],
            action="BUY", requested_shares=1000, filled_shares=1000, internal_shares=0,
            model_entry_price=10.0, paper_fill_price=px, filled_notional=notional,
            requested_notional=10000.0, fill_ratio=1.0, slippage_bps=10.0,
            strategy_allocations=json.dumps([dict(action="BUY", strategy_id="csi500_ind_pv_val_20d_v1", tranche_id="el-1", shares=1000, internal_shares=0, fee_cny=fee)]),
            fee_cny=fee, can_enter=True, reject_reason="", execution_status="FILLED",
        ),
    ])
    holds1 = pd.DataFrame([
        dict(stock_code="sh.600000", strategy_id="csi300_low_beta_buf_v1", tranche_id="ro-1", shares=1000, entry_price=px, mark_price=10.2),
        dict(stock_code="sh.600595", strategy_id="csi500_ind_pv_val_20d_v1", tranche_id="el-1", shares=1000, entry_price=px, mark_price=10.5),
    ])
    holds2 = pd.DataFrame([
        dict(stock_code="sh.600000", strategy_id="csi300_low_beta_buf_v1", tranche_id="ro-1", shares=1000, entry_price=px, mark_price=9.8),
        dict(stock_code="sh.600595", strategy_id="csi500_ind_pv_val_20d_v1", tranche_id="el-1", shares=1000, entry_price=px, mark_price=10.8),
    ])
    cash1 = 100000.0 - 2 * (notional + fee)
    eq1 = cash1 + 1000 * 10.2 + 1000 * 10.5
    eq2 = cash1 + 1000 * 9.8 + 1000 * 10.8

    for i, day in enumerate(days):
        meta = dict(
            trade_date=str(day.date()), status="COMPLETE", account_execution="netted_shares_v1",
            run_id="pilot_test_book", created_at=f"{day.date()}T21:00:00+08:00",
            code_revision="83ea681", data_release_id=f"rel-{i}", evidence_class="rehearsal",
            resolved_config=cfg,
            execution_contract=dict(total_capital_base_cny=100000.0, slippage_mode="fixed", fixed_one_way_slippage_bps=5.0),
        )
        if i == 0:
            nav = pd.DataFrame([dict(trade_date=day, opening_equity_cny=100000.0, equity_cny=100000.0, cash_cny=100000.0, fees_cny=0.0, net_return=0.0, buy_notional_cny=0.0, sell_notional_cny=0.0)])
            s = Session(meta, f"d{i}", plan0, pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), nav, pd.DataFrame())
        elif i == 1:
            c_rec = cash1 + (50.0 if tamper_day1_cash else 0.0)
            nav = pd.DataFrame([dict(trade_date=day, opening_equity_cny=100000.0, equity_cny=eq1, cash_cny=c_rec, fees_cny=2 * fee, net_return=eq1 / 100000.0 - 1.0, buy_notional_cny=2 * notional, sell_notional_cny=0.0)])
            s = Session(meta, f"d{i}", pd.DataFrame(), pd.DataFrame(), fills1, holds1, nav, pd.DataFrame())
        else:
            nav = pd.DataFrame([dict(trade_date=day, opening_equity_cny=eq1, equity_cny=eq2, cash_cny=cash1, fees_cny=0.0, net_return=eq2 / eq1 - 1.0, buy_notional_cny=0.0, sell_notional_cny=0.0)])
            s = Session(meta, f"d{i}", pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), holds2, nav, pd.DataFrame())
        sessions.append(s)

    book_dir = tmp_path / "book"
    for s in sessions:
        d = book_dir / "sessions" / f"trade_date={s.meta['trade_date']}"
        d.mkdir(parents=True, exist_ok=True)
        hashes = {}
        for name, frame in zip(FILES, [s.orders, s.net, s.fills, s.holdings, s.nav, s.attribution], strict=True):
            fp = d / f"{name}.parquet"
            frame.to_parquet(fp, index=False)
            hashes[fp.name] = hashlib.sha256(fp.read_bytes()).hexdigest()
        (d / "manifest.json").write_text(json.dumps(dict(**s.meta, artifacts=hashes)), encoding="utf-8")
    return book_dir, sessions


def test_two_arm_remove_research_only_and_first_divergence(tmp_path: Path) -> None:
    book_dir, sessions = _make_two_strategy_book(tmp_path, tamper_day1_cash=False)

    # Independent shadow recalculation: original arm reconciles cleanly
    orig = recalculate_recorded_book_independent(sessions)
    assert orig["all_passed"]
    assert orig["first_divergence"] is None

    # Remove research_only arm: drops csi300_low_beta_buf_v1, leaves cash uninvested!
    diag = recalculate_recorded_book_independent(sessions, exclude_strategies={"csi300_low_beta_buf_v1"})
    assert diag["ending_cash_cny"] > orig["ending_cash_cny"] + 10000.0
    assert len(diag["ending_lots"]) == 1
    assert diag["ending_lots"][0]["strategy_id"] == "csi500_ind_pv_val_20d_v1"
    # On day 2, sh.600000 fell to 9.8 while sh.600595 rose to 10.8 -> removing research_only improved equity!
    assert diag["ending_equity_cny"] > orig["ending_equity_cny"]

    # Tampered day 1 cash -> first_divergence pinpoints exact day and field
    _, tampered_sessions = _make_two_strategy_book(tmp_path / "tampered", tamper_day1_cash=True)
    bad = recalculate_recorded_book_independent(tampered_sessions)
    assert not bad["all_passed"]
    assert bad["first_divergence"] is not None
    assert bad["first_divergence"]["trade_date"] == "2026-12-17"
    assert bad["first_divergence"]["field"] == "cash_cny"
    assert bad["first_divergence"]["abs_diff"] == pytest.approx(50.0)

    # Full pilot_audit CLI run
    out_dir = tmp_path / "pilot_out"
    rc = pilot_audit_main(["--book", str(book_dir), "--output", str(out_dir)])
    assert rc == 0
    verdict = json.loads((out_dir / "g0_g2_verdict.json").read_text(encoding="utf-8"))
    v = verdict["pilot_test_book"]
    assert v["G0"]["status"] == "BLOCKED"
    assert v["G2"]["shadow_accounting_status"] == "PASS"
    assert v["G2"]["status"] == "BLOCKED"  # missing preopen receipt & 0 sells
    arm_df = pd.read_csv(out_dir / "arm_comparison.csv")
    assert set(arm_df["arm"]) == {"original_research_control", "remove_research_only_cash"}


def test_replay_next_open_0926_is_late_and_remove_research_only(tmp_path: Path) -> None:
    _, sessions = _make_two_strategy_book(tmp_path, entry_model="next_open")
    # 09:26 is before 09:30 (would pass next_vwap) but AFTER 09:25 opening call auction cutoff!
    sessions[0].visible = local("2026-12-17T09:26:00+08:00")
    assert 1 not in arrivals(sessions, Case("skip"))
    assert 2 in arrivals(sessions, Case("verified"))

    # Now make it 09:24:59 -> eligible for next_open on day 1
    sessions[0].visible = local("2026-12-17T09:24:59+08:00")
    assert 1 in arrivals(sessions, Case("skip"))

    # Verify remove_research_only in replay() drops csi300_low_beta_buf_v1
    days = pd.bdate_range("2026-12-16", periods=3)
    bars = pd.DataFrame([
        dict(stock_code=c, trade_date=d, open=10.0, vwap=10.0, close=10.0, adj_factor=1.0, volume=1e7, amount_cny=1e8, up_limit=11.0, down_limit=9.0, is_st_static=False)
        for c in ("sh.600000", "sh.600595")
        for d in days
    ])
    res = replay(sessions, bars, days, Case("verified", "remove_research_only"))
    traded_codes = {t["stock_code"] for t in res["trades"] if t["action"] == "BUY"}
    assert traded_codes == {"sh.600595"}
    blocked_codes = {b["stock_code"] for b in res["blocked"]}
    assert blocked_codes == {"sh.600000"}
