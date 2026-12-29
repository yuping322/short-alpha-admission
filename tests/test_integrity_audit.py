import json
from pathlib import Path

import pandas as pd
import pytest
from short_alpha_admission_extensions.research.paper_review.integrity import (
    allocation_rows,
    overlap,
    reconcile_orders,
    verify,
)
from short_alpha_admission.execution.simulator import ExecutionConfig
from short_alpha_admission.paper.account import plan_account, settle_account


def test_partial_buy_and_minimum_fee_sale():
    dates = pd.bdate_range("2025-04-01", periods=3)
    code = "sh.600001"
    prices = pd.DataFrame(
        dict(
            stock_code=code,
            trade_date=dates,
            volume=1e6,
            open=10.0,
            close=10.0,
            vwap=10.0,
            amount_cny=1e8,
            up_limit=11.0,
            down_limit=9.0,
            is_st_static=False,
        )
    )
    model = ExecutionConfig(
        capital_base_cny=5000,
        min_amount_cny=0,
        one_way_cost=0.0015,
        fixed_slippage_bps=5,
        slippage_mode="fixed",
        sell_stamp_duty_rate=0.0005,
        min_commission_cny=5,
    )
    empty = pd.DataFrame()
    alloc = pd.DataFrame(
        [
            dict(
                strategy_id=sid,
                strategy_version="1",
                tranche_id=sid,
                stock_code=code,
                signal_date=dates[0],
                hold_days=1,
                capital_base_cny=2500,
                industry="A",
                feasible_portfolio_weight=0.3,
            )
            for sid in ("a", "b")
        ]
    )

    def execute(pos, cash, step):
        target = (
            pd.DataFrame([dict(stock_code=code, feasible_weight=0.6)])
            if step == 1
            else empty
        )
        plan = plan_account(
            target,
            pos,
            {code: 10.0},
            equity=5000,
            signal_date=str(dates[step - 1].date()),
            entry_date=dates[step],
            block_star_board=False,
            block_b_share=True,
        )
        return settle_account(
            plan,
            alloc if step == 1 else empty,
            pos,
            prices,
            prices[["trade_date"]],
            model,
            date=str(dates[step].date()),
            cash=cash,
        )

    held, pnl, orders, nav = execute(empty, 2100, 1)
    assert orders.filled_shares.iloc[0] == 200 < orders.requested_shares.iloc[0]
    assert held.shares.sum() == 200
    assert nav["cash_cny"] == pytest.approx(2100 - 2001 - 5)
    assert pnl.portfolio_contribution.sum() == pytest.approx(nav["net_return"])
    assert (
        sum(x["fee_cny"] for x in json.loads(orders.strategy_allocations.iloc[0])) == 5
    )
    held["portfolio_weight"] = held.filled_notional / nav["equity_cny"]
    held, pnl, orders, nav = execute(held, nav["cash_cny"], 2)
    assert held.empty
    assert nav["cash_cny"] == pytest.approx(94 + 1999 - 5 - 1999 * 0.0005)
    assert pnl.portfolio_contribution.sum() == pytest.approx(nav["net_return"])


def test_internal_shares_not_recharged_and_duplicate_fails():
    legs = [
        dict(
            action="SELL",
            strategy_id="a",
            tranche_id="old",
            shares=0,
            internal_shares=100,
            fee_cny=0,
        ),
        dict(
            action="BUY",
            strategy_id="b",
            tranche_id="new",
            shares=200,
            internal_shares=100,
            fee_cny=5,
        ),
    ]
    frame = pd.DataFrame(
        [
            dict(
                book="x",
                signal_date="2025-04-01",
                trade_date="2025-04-02",
                action="BUY",
                stock_code="a",
                plan_sha256="abc",
                preopen=True,
                strategy_allocations=json.dumps(legs),
                filled_shares=200,
                internal_shares=100,
                fee_cny=5,
            )
        ]
    )
    out = allocation_rows(frame)
    assert out.fee_cny.sum() == 5 and out.shares.sum() == 200
    with pytest.raises(ValueError, match="fee mismatch"):
        allocation_rows(frame.assign(fee_cny=10))
    with pytest.raises(ValueError, match="internal transfer"):
        allocation_rows(frame.assign(internal_shares=200))
    with pytest.raises(ValueError, match="ambiguous"):
        reconcile_orders(pd.concat([frame, frame]), frame, pd.DataFrame())


def test_overlap_keeps_books_and_event_identity():
    pos = pd.DataFrame(
        [
            dict(
                book=book,
                trade_date="2025-04-03",
                strategy_id="test",
                tranche_id=code,
                signal_date="2025-04-01",
                stock_code=code,
                portfolio_weight=w,
            )
            for book, code, w in [("x", "a", 0.2), ("y", "a", 0.3), ("y", "b", 0.3)]
        ]
    )
    rows = overlap(pos, pos.assign(shares=100, action="BUY")).iloc[0]
    assert rows.common_names == 1 and rows.account_weight_overlap == pytest.approx(0.2)
    assert rows.sleeve_weight_overlap == pytest.approx(0.5)
    assert rows.signal_events == 2 and rows.signal_events_before_dedup == 3


def test_missing_or_invalid_archive_digest(tmp_path):
    (tmp_path / "SHA256SUMS").write_text("")
    with pytest.raises(ValueError, match="unsealed"):
        verify(tmp_path)
    (tmp_path / "SHA256SUMS").write_text("wrong  SHA256SUMS")
    with pytest.raises(ValueError, match="corrupt"):
        verify(tmp_path)


def test_paired_research_only():
    root = Path(__file__).resolve().parents[1]
    spec = pd.read_csv(root / "docs/operations/INTEGRITY_PAIRS.csv")
    assert not spec.duplicated(["study", "arm"]).any()
    assert spec.groupby("study").arm.apply(lambda x: "original" in set(x)).all()
    assert spec.status.eq("design_only").all() and spec.requires.notna().all()
    assert set(spec.study) == {
        "repair",
        "atk",
        "spear6",
        "spear7",
        "csi500",
        "l3a",
        "sue",
    }
    atk = spec[spec.study == "atk"]
    assert atk.brar.le(0.25).all() and atk.ind_pv.le(0.15).all()
    assert (atk.brar + atk.ind_pv + atk.reserve).round(6).eq(0.40).all()
