"""B05. Exercise the real netted paper session and its on-disk commit boundary."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path

import pandas as pd
import pytest

from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission.paper import main
from short_alpha_admission.execution.simulator import ExecutionConfig
from short_alpha_admission.paper.account import plan_account, settle_account
from short_alpha_admission.plugins.configs import run_config


PROJECT = Path(__file__).resolve().parents[1]
SID = "val_lowvol_liquid_20d_v1"
CODE = "sh.688779"
DAYS = tuple(pd.bdate_range("2026-12-07", "2026-12-16").strftime("%Y-%m-%d"))


class _Market:
    """One STAR name. Stop on day 3, suspension, two locked days, then thin liquidity."""

    def read(self, dataset, request):
        dates = pd.bdate_range(request.start, request.end)
        if dataset == "trade_calendar":
            return pd.DataFrame({"trade_date": dates, "is_open": 1})
        frame = pd.DataFrame({"trade_date": dates, "stock_code": CODE})
        days = frame.trade_date.dt.strftime("%Y-%m-%d")
        if dataset == "stock_daily":
            price = days.map(dict(zip(DAYS, (10, 10, 8.5, 8.5, 6.8, 5.44, 5.34, 5.50)))).fillna(10)
            volume = days.map({DAYS[3]: 0, DAYS[6]: 12_500}).fillna(5_000_000)
            # 0.10 cash dividend on day 7. Ex-dividend raw VWAP, flat adjusted close.
            return frame.assign(
                open=price,
                close=price,
                vwap=price,
                volume_shares=volume,
                amount_cny=price * volume,
                adj_factor=days.ge(DAYS[6]).map({False: 1.0, True: 5.44 / 5.34}),
            )
        if dataset == "stk_limit":
            prior = days.map(dict(zip(DAYS, (10, 10, 10, 8.5, 8.5, 6.8, 5.34, 5.34)))).fillna(10)
            return frame.assign(up_limit=(prior * 1.2).round(2), down_limit=(prior * 0.8).round(2))
        if dataset == "st_flags_pit":
            return frame.assign(is_st_pit=False)
        if dataset == "industry_pit":
            return frame.assign(industry_l2="Battery")
        raise AssertionError(dataset)

    def snapshot(self):
        return {}


@pytest.fixture
def run_day(tmp_path, monkeypatch):
    config = run_config("live_low_turnover_v1", project_root=PROJECT)
    config = replace(
        config,
        scenarios=tuple(replace(s, min_commission_cny=5.0) for s in config.scenarios),
    )
    spec = main.resolve_registry(PROJECT, [SID])[0]

    def build(_root, _start, end, *, data_provider):
        # A single signal. Subsequent exit plans must survive days with no new ideas.
        frame = pd.DataFrame([{"signal_date": DAYS[0], "stock_code": CODE}])
        return normalise_signals(
            frame, SID, spec.version, spec.hold_days, "test", "test", "test"
        ), pd.DataFrame()

    monkeypatch.setattr(main, "resolve_registry", lambda *_: [replace(spec, builder=build)])
    monkeypatch.setattr(main, "local_provider_from_config", lambda *_: _Market())
    monkeypatch.setattr(main, "_source_health", lambda *_: pd.DataFrame())
    monkeypatch.setattr(main, "release_manifest", lambda *_: (None, None))

    def run(book, date):
        session = main.run_paper_daily(
            root=tmp_path,
            project_root=PROJECT,
            strategy_ids=[SID],
            config=config,
            history_start="2026-11-01",
            output_root=tmp_path,
            run_id=book,
            trade_date=date,
            capital_base_cny=1_000_000,
            cost=0.001,
            paper_slippage_bps=10.0,
            participation_rate=0.02,
            account_execution=True,
        )
        assert session == tmp_path / book / "sessions" / f"trade_date={date}"
        return session

    return run


def _read(session, name):
    return pd.read_parquet(session / f"{name}.parquet")


def test_blocked_exits_keep_risk_then_partial_sale_and_odd_lot_close(run_day):
    # Independent ledger. The flat adjusted close means 400 * 0.10 cash on day 7,
    # before selling 250 shares (2% of 12,500). A 10bp adverse fill on each side
    # and a 5 CNY minimum commission apply only to the three actual trades.
    expected = [
        # holdings, marked value, buy, sell, fee, cash
        (0, 0, 0, 0, 0, 1_000_000),
        (400, 4000, 4004, 0, 5, 995_991),
        (400, 3400, 0, 0, 0, 995_991),
        (400, 3400, 0, 0, 0, 995_991),
        (400, 2720, 0, 0, 0, 995_991),
        (400, 2176, 0, 0, 0, 995_991),
        (150, 801, 0, 1333.665, 5, 997_359.665),
        (0, 0, 0, 824.175, 5, 998_178.84),
    ]
    opening = 1_000_000
    for i, (day, values) in enumerate(zip(DAYS, expected, strict=True)):
        shares, market_value, bought, sold, fees, cash = values
        session = run_day("path", day)
        (account,) = _read(session, "portfolio_daily_pnl").itertuples()
        positions = _read(session, "holdings")
        assert positions.empty == (shares == 0)
        if shares:
            (lot,) = positions.itertuples()
            assert (lot.stock_code, lot.shares, lot.day_index) == (CODE, shares, i - 1)
            assert lot.filled_notional == pytest.approx(market_value, abs=0.01)
            assert lot.exit_due == (i >= 2)
            assert lot.exit_reason == ("STOP_LOSS" if i >= 2 else "")
        equity = cash + market_value
        assert (
            account.opening_equity_cny,
            account.buy_notional_cny,
            account.sell_notional_cny,
            account.fees_cny,
            account.cash_cny,
            account.equity_cny,
        ) == pytest.approx((opening, bought, sold, fees, cash, equity), abs=0.01)
        assert account.post_fill_total_weight == pytest.approx(market_value / equity)
        if i:
            (daily,) = _read(session, "daily_pnl").itertuples()
            assert daily.portfolio_contribution * opening == pytest.approx(equity - opening, abs=0.01)
            assert daily.entry_fee + daily.exit_fee == pytest.approx(fees, abs=0.01)
        opening = equity
        orders = _read(session, "netted_orders")
        if 2 <= i <= 6:
            (order,) = orders.itertuples()
            assert (order.action, order.order_shares, order.liquidate) == (
                "SELL",
                shares,
                True,
            )
            assert order.planned_entry_date == pd.Timestamp(DAYS[i + 1])
        if i == 7:
            assert orders.empty

    fills = _read(session.parents[1], "paper_fill_log")
    assert fills.entry_date.tolist() == [pd.Timestamp(DAYS[i]) for i in (1, 3, 4, 5, 6, 7)]
    assert fills[
        [
            "action",
            "requested_shares",
            "filled_shares",
            "fee_cny",
            "execution_status",
            "reject_reason",
        ]
    ].values.tolist() == [
        ["BUY", 400, 400, 5, "FILLED", ""],
        ["SELL", 400, 0, 0, "REJECTED", "SUSPENDED"],
        ["SELL", 400, 0, 0, "REJECTED", "LIMIT_DOWN_LOCKED"],
        ["SELL", 400, 0, 0, "REJECTED", "LIMIT_DOWN_LOCKED"],
        ["SELL", 400, 250, 5, "PARTIAL", "CAPACITY"],
        ["SELL", 150, 150, 5, "FILLED", ""],
    ]
    assert fills.internal_shares.eq(0).all()
    legs = [leg for row in fills.strategy_allocations for leg in json.loads(row)]
    assert [(leg["action"], leg["shares"], leg["fee_cny"]) for leg in legs] == [
        ("BUY", 400, 5),
        ("SELL", 250, 5),
        ("SELL", 150, 5),
    ]
    assert len({leg["tranche_id"] for leg in legs}) == 1


def test_interrupted_sessions_recover_once_from_committed_account(tmp_path, run_day, monkeypatch):
    """Fault injection at four boundaries, including repeated failure on the dividend day."""
    clean = [run_day("clean", day) for day in DAYS]
    book = tmp_path / "resumed"
    state = book / "state.json"
    real_write, real_replace = main.atomic_write_parquet, Path.replace

    def fail_after_write(frame, path):
        real_write(frame, path)
        if path.name == artifact:
            if artifact == "fills.parquet":
                assert frame.execution_status.tolist() == ["PARTIAL"]
            raise InterruptedError("staged")

    def fail_at_commit(source, destination):
        if destination == final:
            if committed:
                real_replace(source, destination)
            raise InterruptedError("commit")
        return real_replace(source, destination)

    for i, day in enumerate(DAYS):
        final = book / "sessions" / f"trade_date={day}"
        if i in (0, 6):
            artifact = "netted_orders.parquet" if i == 0 else "fills.parquet"
            with monkeypatch.context() as mp:
                mp.setattr(main, "atomic_write_parquet", fail_after_write)
                with pytest.raises(InterruptedError, match="staged"):
                    run_day("resumed", day)
            assert not final.exists()
            if i == 0:
                assert not state.exists()
            else:
                assert json.loads(state.read_text())["last_trade_date"] == DAYS[i - 1]
        if i == 6:
            for committed in (False, True):
                with monkeypatch.context() as mp:
                    mp.setattr(Path, "replace", fail_at_commit)
                    with pytest.raises(InterruptedError, match="commit"):
                        run_day("resumed", day)
                assert final.exists() == committed
                assert json.loads(state.read_text())["last_trade_date"] == DAYS[i - 1]
        session = run_day("resumed", day)
        assert json.loads(state.read_text())["last_trade_date"] == day
        if i in (6, 7):
            before = (session / "manifest.json").read_bytes()
            assert run_day("resumed", day) == session
            assert (session / "manifest.json").read_bytes() == before
        for name in (
            "netted_orders",
            "planned_orders",
            "fills",
            "holdings",
            "daily_pnl",
            "portfolio_daily_pnl",
        ):
            pd.testing.assert_frame_equal(_read(session, name), _read(clean[i], name), check_exact=True)
    assert len(list((book / "sessions").glob("trade_date=*"))) == len(DAYS)
    for name in ("paper_fill_log", "paper_holdings", "paper_portfolio_daily_pnl"):
        pd.testing.assert_frame_equal(_read(book, name), _read(tmp_path / "clean", name), check_exact=True)


def test_legacy_fills_remain_sealed_when_new_attribution_is_appended(run_day, monkeypatch):
    # Emulate the prior schema at initial serialization, before manifest hashing.
    new_fields = [
        "original_action",
        "original_requested_shares",
        "original_requested_notional",
        "original_reject_reason",
        "fallback_sell_reject_reason",
    ]
    write = main.atomic_write_parquet

    def legacy_write(frame, path):
        if path.name == "fills.parquet":
            frame = frame.drop(columns=new_fields)
        write(frame, path)

    run_day("mixed", DAYS[0])
    with monkeypatch.context() as mp:
        mp.setattr(main, "atomic_write_parquet", legacy_write)
        old = run_day("mixed", DAYS[1])
    archived = (old / "fills.parquet").read_bytes()
    assert run_day("mixed", DAYS[1]) == old
    run_day("mixed", DAYS[2])
    latest = run_day("mixed", DAYS[3])
    assert (old / "fills.parquet").read_bytes() == archived
    fills = _read(latest.parents[1], "paper_fill_log")
    assert fills.action.tolist() == ["BUY", "SELL"]
    assert fills.loc[0, new_fields].isna().all()
    assert fills.loc[1, "original_reject_reason"] == "SUSPENDED"
    assert _read(latest, "portfolio_daily_pnl").cash_cny.tolist() == pytest.approx([995_991], abs=0.01)


def _settle_expiry(*, code="sz.000001", split=1.0, buy=False, price, volume):
    """Settle a frozen 1000-share lot, optionally against a 1200-share new target."""
    dates = pd.to_datetime(DAYS[:2])
    prior = pd.DataFrame(
        [
            dict(
                stock_code=code,
                strategy_id="expiring",
                strategy_version="v1",
                tranche_id="old",
                industry="Battery",
                signal_date=dates[0],
                entry_date=dates[0],
                hold_days=2,
                day_index=0,
                shares=1000,
                entry_price=10.0,
                mark_price=10.0,
                peak_close=10.0,
                capital_base_cny=100_000.0,
                portfolio_weight=0.1,
                exit_due=True,
                exit_reason="HOLD_EXPIRY",
            )
        ]
    )
    target = (
        pd.DataFrame([dict(stock_code=code, feasible_weight=0.12, industry="Battery")])
        if buy
        else pd.DataFrame()
    )
    buyers = target.rename(columns={"feasible_weight": "feasible_portfolio_weight"}).assign(
        strategy_id="buyer",
        strategy_version="v1",
        tranche_id="new",
        signal_date=dates[0],
        hold_days=2,
        capital_base_cny=100_000.0,
    )
    plan = plan_account(
        target,
        prior,
        {code: 10.0},
        equity=100_000.0,
        signal_date=DAYS[0],
        entry_date=dates[1],
        block_b_share=True,
        block_star_board=False,
    )
    bars = pd.DataFrame(
        dict(
            stock_code=code,
            trade_date=dates,
            open=[10, price],
            close=[10, price],
            vwap=[10, price],
            up_limit=[11, 11 / split],
            down_limit=[9, 9 / split],
            volume=[5_000_000, volume],
            amount_cny=[50_000_000, volume * price],
            adj_factor=[1, split],
            split_ratio=[1, split],
            is_st_static=False,
        )
    )
    config = ExecutionConfig(
        capital_base_cny=100_000.0,
        one_way_cost=0.00025,
        min_commission_cny=5,
        sell_stamp_duty_rate=0.0005,
        participation_rate=0.02,
    )
    frozen = plan.copy()
    positions, _, fills, account = settle_account(
        plan,
        buyers,
        prior,
        bars,
        bars[["trade_date"]],
        config,
        date=DAYS[1],
        cash=90_000,
    )
    pd.testing.assert_frame_equal(plan, frozen, check_exact=True)
    (fill,) = fills.itertuples()
    return positions, fill, account


@pytest.mark.parametrize(
    "code, split, price, volume, requested, filled, status",
    [
        ("sz.000001", 2, 5, 1_000_000, 2000, 2000, "FILLED"),
        ("sz.000001", 2, 5, 75_000, 2000, 1500, "PARTIAL"),
        ("sz.000001", 0.5, 20, 1_000_000, 500, 500, "FILLED"),
        ("sh.600000", 2, 5, 1_000_000, 1000, 1000, "FILLED"),  # bonus still locked
    ],
)
def test_split_sale_uses_ex_date_units(code, split, price, volume, requested, filled, status):
    positions, fill, account = _settle_expiry(code=code, split=split, price=price, volume=volume)
    assert (
        fill.original_action,
        fill.original_requested_shares,
        fill.original_requested_notional,
    ) == (
        "SELL",
        1000,
        10_000,
    )
    assert (fill.action, fill.requested_shares, fill.filled_shares) == (
        "SELL",
        requested,
        filled,
    )
    assert fill.requested_notional == requested * price
    assert fill.fill_ratio == pytest.approx(filled / requested)
    assert fill.execution_status == status
    assert fill.reject_reason == ("CAPACITY" if status == "PARTIAL" else "")
    assert positions.shares.sum() == 1000 * split - filled
    fee = 5 + filled * price * 0.0005
    assert account["cash_cny"] == pytest.approx(90_000 + filled * price - fee, abs=0.01)
    assert account["equity_cny"] == pytest.approx(100_000 - fee, abs=0.01)


@pytest.mark.parametrize(
    "volume, filled, status, reason",
    [
        (1_000_000, 1000, "FILLED", ""),
        (15_000, 300, "PARTIAL", "CAPACITY"),
    ],
)
def test_buy_rejection_preserved_separately_from_replacement_sale(volume, filled, status, reason):
    positions, fill, account = _settle_expiry(buy=True, price=11.0, volume=volume)
    assert (
        fill.original_action,
        fill.original_requested_shares,
        fill.original_requested_notional,
    ) == (
        "BUY",
        200,
        2000,
    )
    assert fill.original_reject_reason == "LIMIT_UP_LOCKED"
    assert (fill.action, fill.requested_shares, fill.requested_notional) == (
        "SELL",
        1000,
        11_000,
    )
    assert (fill.filled_shares, fill.execution_status, fill.reject_reason) == (
        filled,
        status,
        reason,
    )
    assert fill.fill_ratio == pytest.approx(filled / 1000)
    assert positions.shares.sum() == 1000 - filled
    assert account["buy_notional_cny"] == 0
    assert account["cash_cny"] == pytest.approx(90_000 + filled * 11 - 5 - filled * 11 * 0.0005, abs=0.01)


def test_both_sides_rejected_preserve_single_original_order():
    positions, fill, account = _settle_expiry(buy=True, price=9.0, volume=1_000_000)
    assert (fill.action, fill.requested_shares, fill.execution_status) == (
        "BUY",
        200,
        "REJECTED",
    )
    assert (
        fill.fallback_sell_reject_reason
        == fill.original_reject_reason
        == fill.reject_reason
        == "LIMIT_DOWN_LOCKED"
    )
    assert positions.shares.sum() == 1000
    assert account["cash_cny"] == 90_000
    assert account["fees_cny"] == 0
