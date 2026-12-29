"""Minimal regression tests for Round 3 red-team audit fixes (R3-01 .. R3-12)."""
from __future__ import annotations

from datetime import date
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.config.runtime import PortfolioRiskConfig
from short_alpha_admission.execution.accounting import _bar_adjusted_return, _precompute_stock_sessions
from short_alpha_admission.execution.forensics_gate import apply_forensics_gate
from short_alpha_admission.execution.risk import project_account_intents
from short_alpha_admission.execution.simulator import ExecutionConfig, apply_execution
from short_alpha_admission.paper.account import _buy_headroom, settle_account
from short_alpha_admission.paper.book import close_book_at_cutover, read_book_closure
from short_alpha_admission.paper.rebalance import (
    _reference_price_map,
    allocate_shared_event_cash_pool,
    allocate_spear_cash_sweep,
    cap_sparse_sleeve_weights,
    concentrate_signals_for_capital,
)
from short_alpha_admission.paper.spear import rehearsal_card
from short_alpha_admission.refresh.index_notices import _quiet_day, check_index_notices
from short_alpha_admission_extensions.intraday.auction_replay import (
    AuctionReplayConfig,
    run_auction_replay,
)


def _load_script(name: str):
    path = Path(__file__).resolve().parents[1] / "scripts" / name
    spec = importlib.util.spec_from_file_location(f"_saa_r3_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_r3_01_c2_gapguard_rejects_zero_or_nonfinite_open_price() -> None:
    mod = _load_script("run_c2_premarket_gapguard.py")
    dates = pd.date_range("2026-01-05", periods=25, freq="B")
    spy = pd.Series([100.0] * 24 + [95.0], index=dates)  # -5% panic trigger
    vix = pd.Series([15.0] * 24 + [20.0], index=dates)
    # Supply the full bond MA60 so this regression isolates the auction price.
    bond = pd.Series(100.0, index=pd.bdate_range(end=dates[-1], periods=60))
    trade_date = (dates[-1] + pd.Timedelta(days=1)).strftime("%Y-%m-%d")

    # Zero open price must NOT compute -100% gap and emit BUY_159915
    res_zero = mod.evaluate_c2_premarket(
        trade_date=trade_date,
        spy_series=spy,
        vix_series=vix,
        bond_511260_close=bond,
        etf_159915_open=0.0,
        etf_159915_prev_close=2.0,
    )
    assert res_zero["action"] == "PENDING_0925_OPEN"
    assert res_zero["open_gap_pct"] is None

    # NaN open price must NOT silently emit SKIP_GAP_GUARD
    res_nan = mod.evaluate_c2_premarket(
        trade_date=trade_date,
        spy_series=spy,
        vix_series=vix,
        bond_511260_close=bond,
        etf_159915_open=float("nan"),
        etf_159915_prev_close=2.0,
    )
    assert res_nan["action"] == "PENDING_0925_OPEN"


def test_r3_02_forensics_gate_handles_null_action_and_nonfinite_weights() -> None:
    signals = pd.DataFrame({
        "stock_code": ["sh.600000", "sz.000001"],
        "signal_date": ["2026-04-10", "2026-04-10"],
        "weight": [0.5, float("inf")],
    })
    forensics = pd.DataFrame({
        "stock_code": ["sh.600000", "sz.000001"],
        "ann_date": ["2026-04-01", "2026-04-01"],
        "gate_action": [None, np.nan],
    })
    out, summary = apply_forensics_gate(signals, forensics, asof_date="2026-04-10", renorm_weights=True)
    assert len(out) == 2
    assert list(out["forensics_gate_action"]) == ["PASS", "PASS"]
    assert np.all(np.isfinite(out["weight"]))
    assert summary["pass_count"] == 2

    with pytest.raises(ValueError, match="reduce_multiplier"):
        apply_forensics_gate(signals, forensics, asof_date="2026-04-10", reduce_multiplier=float("nan"))


def test_r3_03_risk_projection_fails_closed_on_nonfinite_caps_and_holdings() -> None:
    signals = pd.DataFrame({
        "strategy_id": ["s1"],
        "stock_code": ["sh.600000"],
        "signal_date": ["2026-04-10"],
        "target_weight": [0.5],
    })
    with pytest.raises(ValueError, match="max_single_name_weight"):
        project_account_intents(
            signals,
            {"s1": 1.0},
            max_total_weight=1.0,
            max_single_name_weight=float("nan"),
        )
    with pytest.raises(ValueError, match="max_total_weight"):
        project_account_intents(
            signals,
            {"s1": 1.0},
            max_total_weight=float("inf"),
            max_single_name_weight=0.2,
        )
    bad_existing = pd.DataFrame({"stock_code": ["sh.600000"], "weight": [float("inf")]})
    with pytest.raises(ValueError, match="existing_holdings weights must be finite"):
        project_account_intents(
            signals,
            {"s1": 1.0},
            max_total_weight=1.0,
            max_single_name_weight=0.2,
            existing_holdings=bad_existing,
        )


def test_r3_04_check_paper_ledgers_rejects_malformed_cal_date() -> None:
    mod = _load_script("check_paper_ledgers.py")
    with pytest.raises(ValueError, match="Invalid SSE calendar date"):
        mod.previous_session([{"cal_date": "20260410extra", "is_open": "1"}], date(2026, 4, 11))


def test_r3_05_account_buy_headroom_and_settle_fail_closed_on_nan() -> None:
    holdings = pd.DataFrame({
        "stock_code": ["sh.600000"],
        "industry": ["Bank"],
        "shares": [100],
        "mark_price": [float("nan")],
        "strategy_id": ["s1"],
    })
    risk = PortfolioRiskConfig(max_total_weight=1.0, max_single_name_weight=0.2)
    headroom = _buy_headroom(
        holdings,
        [],
        risk,
        equity=100_000.0,
        stock_code="sz.000001",
        industry="Tech",
        sleeve_budgets={},
        buyers=pd.DataFrame(),
        exits=pd.DataFrame(),
        internal=0,
        execution_price=10.0,
    )
    assert headroom == 0.0

    with pytest.raises(ValueError, match="cash must be finite"):
        settle_account(
            pd.DataFrame(),
            pd.DataFrame(),
            pd.DataFrame(),
            pd.DataFrame(),
            pd.DataFrame(),
            ExecutionConfig(),
            date="2026-04-10",
            cash=float("nan"),
        )


def test_r3_06_rebalance_guards_nonfinite_budgets_and_prices() -> None:
    sigs = pd.DataFrame({
        "signal_date": ["2026-04-10"],
        "stock_code": ["sh.600000"],
        "target_weight": [0.5],
    })
    out_conc = concentrate_signals_for_capital(
        sigs,
        sleeve_budget_cny=float("nan"),
        min_position_notional_cny=10_000.0,
    )
    assert len(out_conc) == 1

    out_cap = cap_sparse_sleeve_weights(sigs, sleeve_allocation=float("nan"))
    assert float(out_cap["target_weight"].iloc[0]) == 0.5

    px_df = pd.DataFrame({"stock_code": ["sh.600000", "sz.000001"], "close": [10.0, float("inf")]})
    assert _reference_price_map(px_df) == {"sh.600000": 10.0}

    with pytest.raises(ValueError, match="pool_budget_weight"):
        allocate_shared_event_cash_pool(["e1"], pool_budget_weight=float("nan"))

    with pytest.raises(ValueError, match="total_budget_weight"):
        allocate_spear_cash_sweep("base", {"p1": 0.4}, {"p1": 1.0}, total_budget_weight=float("inf"))


def test_r3_07_accounting_vwap_masks_nonpositive_amount_and_bar_return_rejects_inf() -> None:
    sessions = pd.DatetimeIndex([pd.Timestamp("2026-04-10")])
    prices = pd.DataFrame({
        "stock_code": ["sh.600000"],
        "trade_date": [pd.Timestamp("2026-04-10")],
        "open": [10.0],
        "close": [10.5],
        "volume": [1000.0],
        "amount_cny": [-500.0],
    })
    aligned = _precompute_stock_sessions(prices, sessions, True, True)
    vwap_arr = aligned["sh.600000"][5]["next_vwap"][0]
    assert float(vwap_arr[0]) == pytest.approx(10.5)

    assert np.isnan(_bar_adjusted_return(float("inf"), 10.0, 1.0, 1.0, 0.0))
    assert _bar_adjusted_return(11.0, 10.0, float("inf"), 1.0, 5.0) == pytest.approx(0.05)


def test_r3_08_simulator_rejects_inf_entry_price_and_capacity() -> None:
    prices = pd.DataFrame({
        "stock_code": ["sh.600000", "sh.600000"],
        "trade_date": [pd.Timestamp("2026-04-09"), pd.Timestamp("2026-04-10")],
        "open": [10.0, float("inf")],
        "close": [10.0, 10.5],
        "vwap": [10.0, float("inf")],
        "volume": [1_000_000.0, 1_000_000.0],
        "amount_cny": [20_000_000.0, 20_000_000.0],
    })
    signals = pd.DataFrame({
        "strategy_id": ["s1"],
        "strategy_version": ["v1"],
        "signal_date": [pd.Timestamp("2026-04-09")],
        "stock_code": ["sh.600000"],
        "target_weight": [0.1],
        "hold_days": [1],
    })
    executed = apply_execution(signals, prices, ExecutionConfig(entry_model="next_vwap"))
    assert bool(executed["can_enter"].iloc[0]) is False
    assert executed["reject_reason"].iloc[0] == "PRICE_MISSING"


def test_r3_09_auction_replay_rejects_nan_auction_volume() -> None:
    daily = pd.DataFrame({
        "stock_code": ["sz.000001", "sz.000001"],
        "trade_date": ["2026-04-09", "2026-04-10"],
        "open": [10.0, 11.0],
        "high": [11.0, 11.5],
        "low": [9.8, 10.8],
        "close": [11.0, 11.2],
        "volume": [100_000.0, 100_000.0],
        "up_limit": [11.0, 12.1],
        "down_limit": [9.0, 9.9],
    })
    auction = pd.DataFrame({
        "trade_date": ["2026-04-10"],
        "stock_code": ["sz.000001"],
        "open_price": [11.0],
        "auction_volume": [float("nan")],
    })
    chk = pd.DataFrame(columns=["trade_date", "stock_code", "px_0930", "px_1125", "px_1450"])
    res = run_auction_replay(daily, auction, chk, config=AuctionReplayConfig(min_auc_vol_ratio=0.05))
    assert res.summary["n_trades"] == 0
    assert int(res.daily_nav["n_positions"].max()) == 0


def test_r3_10_spear_rehearsal_card_rejects_nan_weight() -> None:
    fake_card = SimpleNamespace(
        strategy_id="right_trend_quality_mom_20d_v1",
        max_portfolio_weight=float("nan"),
        raw={"risk_budget": {}},
    )
    with pytest.raises(ValueError, match="disabled card"):
        rehearsal_card(fake_card)


def test_r3_11_index_notices_rejects_path_traversal_and_non_dict_payload(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Invalid trade_date"):
        check_index_notices(tmp_path, "../../etc/passwd")
    with pytest.raises(ValueError, match="JSON object"):
        _quiet_day(b"[1, 2, 3]", "2026-04-10")


def test_r3_12_book_closure_rejects_non_dict_json_and_trailing_date_junk(tmp_path: Path) -> None:
    (tmp_path / "book_closure.json").write_text("[1, 2, 3]", encoding="utf-8")
    res = read_book_closure(tmp_path)
    assert res["status"] == "INVALID_CLOSURE"

    with pytest.raises(ValueError, match="cutover_trade_date must be YYYY-MM-DD"):
        close_book_at_cutover(tmp_path, successor_book="next_book", cutover_trade_date="2026-04-10extra")
