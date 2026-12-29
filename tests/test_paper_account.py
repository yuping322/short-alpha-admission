from __future__ import annotations

import pandas as pd
import pytest

from short_alpha_admission.execution.simulator import ExecutionConfig
from short_alpha_admission.paper.account import plan_account, settle_account


def test_star_account_uses_one_net_order_and_reconciles_cash_and_pnl() -> None:
    code = "sh.688779"
    capital = 100_000.0
    prices = pd.DataFrame([
        (code, pd.Timestamp(date), price, price, price, 100_000, 50_000_000, price * 1.2, price * 0.8, False)
        for date, price in [("2026-12-07", 10.0), ("2026-12-08", 10.0), ("2026-12-09", 10.5)]
    ], columns=[
        "stock_code", "trade_date", "open", "vwap", "close", "volume", "amount_cny",
        "up_limit", "down_limit", "is_st_static",
    ])
    config = ExecutionConfig(capital_base_cny=capital, min_amount_cny=0, one_way_cost=0.001)
    target = pd.DataFrame([{"stock_code": code, "feasible_weight": 0.0251}])
    allocations = pd.DataFrame([
        {"stock_code": code, "strategy_id": sid, "strategy_version": "v1", "tranche_id": sid,
         "signal_date": pd.Timestamp("2026-12-07"), "hold_days": 2, "capital_base_cny": 10_000.0,
         "feasible_portfolio_weight": weight, "industry": "Battery"}
        for sid, weight in [("a", 0.0126), ("b", 0.0125)]
    ])
    empty = pd.DataFrame()
    plan = plan_account(target, empty, {code: 10.0}, equity=capital, signal_date="2026-12-07",
                        entry_date=pd.Timestamp("2026-12-08"), block_b_share=True, block_star_board=False)
    assert plan[["action", "order_shares"]].iloc[0].tolist() == ["BUY", 251]
    positions, pnl, fills, account = settle_account(
        plan, allocations, empty, prices, prices[["trade_date"]], config, date="2026-12-08", cash=capital,
    )
    assert len(fills) == 1
    assert fills["filled_shares"].iloc[0] == 251
    assert list(positions["shares"]) == [126, 125]
    assert account["cash_cny"] == pytest.approx(97_487.49)
    assert account["equity_cny"] == pytest.approx(99_997.49)
    assert pnl["portfolio_contribution"].sum() == pytest.approx(account["net_return"])

    marked = positions.assign(portfolio_weight=positions["filled_notional"] / account["equity_cny"])
    renewal_target = target.assign(feasible_weight=2510.1 / account["equity_cny"])
    renewal = plan_account(
        renewal_target, marked, {code: 10.0}, equity=account["equity_cny"], signal_date="2026-12-08",
        entry_date=pd.Timestamp("2026-12-09"), block_b_share=True, block_star_board=False,
    )
    assert renewal[["action", "order_shares"]].iloc[0].tolist() == ["HOLD", 0]
    renewed, _, transfers, renewed_account = settle_account(
        renewal, allocations.assign(tranche_id=["next-a", "next-b"], signal_date=pd.Timestamp("2026-12-08")),
        positions, prices, prices[["trade_date"]], config, date="2026-12-09", cash=account["cash_cny"],
    )
    assert set(renewed["tranche_id"]) == {"next-a", "next-b"}
    assert transfers[["execution_status", "internal_shares", "filled_shares"]].iloc[0].tolist() == [
        "INTERNAL_TRANSFER", 251, 0,
    ]
    assert renewed_account["cash_cny"] == account["cash_cny"]
    assert renewed_account["fees_cny"] == 0

    plan = plan_account(empty, marked,
                        {code: 10.0}, equity=account["equity_cny"], signal_date="2026-12-08",
                        entry_date=pd.Timestamp("2026-12-09"), block_b_share=True, block_star_board=False)
    assert plan[["action", "order_shares"]].iloc[0].tolist() == ["SELL", 251]
    positions, pnl, fills, account = settle_account(
        plan, empty, positions, prices, prices[["trade_date"]], config, date="2026-12-09",
        cash=account["cash_cny"],
    )
    assert positions.empty
    assert fills["filled_shares"].iloc[0] == 251
    assert account["cash_cny"] == pytest.approx(100_120.3545)
    assert pnl["portfolio_contribution"].sum() == pytest.approx(account["net_return"])


def test_star_buy_below_exchange_minimum_does_not_become_an_order() -> None:
    result = plan_account(
        pd.DataFrame([{"stock_code": "sh.688779", "feasible_weight": 0.0199}]), pd.DataFrame(),
        {"sh.688779": 10.0}, equity=100_000.0, signal_date="2026-12-07",
        entry_date=pd.Timestamp("2026-12-08"), block_b_share=True, block_star_board=False,
    )
    assert result[["action", "order_shares"]].iloc[0].tolist() == ["LOT_TOO_SMALL", 0]


def test_rehearsal_consumes_the_frozen_account_orders(tmp_path, monkeypatch) -> None:
    from dataclasses import replace
    from pathlib import Path

    from short_alpha_admission.contracts.signals import normalise_signals
    from short_alpha_admission.paper import main
    from short_alpha_admission.plugins.configs import run_config

    project = Path(__file__).resolve().parents[1]
    config = run_config("live_low_turnover_v1", project_root=project)
    assert not config.block_star_board
    sid = "val_lowvol_liquid_20d_v1"
    code = "sh.688779"
    spec = main.resolve_registry(project, [sid])[0]

    def build(_root, _start, end, *, data_provider):
        frame = pd.DataFrame([{"signal_date": end, "stock_code": code}])
        return normalise_signals(frame, sid, spec.version, spec.hold_days, "test", "test", "test"), pd.DataFrame()

    class Provider:
        def read(self, dataset, request):
            dates = pd.bdate_range(request.start, request.end)
            if dataset == "trade_calendar":
                return pd.DataFrame({"trade_date": dates, "is_open": 1})
            frame = pd.DataFrame({"trade_date": dates, "stock_code": code})
            if dataset == "stock_daily":
                return frame.assign(open=10.0, close=10.0, vwap=10.0, volume_shares=1_000_000, amount_cny=50_000_000)
            if dataset == "stk_limit":
                return frame.assign(up_limit=12.0, down_limit=8.0)
            if dataset == "st_flags_pit":
                return frame.assign(is_st_pit=False)
            if dataset == "industry_pit":
                return frame.assign(industry_l2="Battery")
            raise AssertionError(dataset)

        def snapshot(self):
            return {}

    monkeypatch.setattr(main, "resolve_registry", lambda *_: [replace(spec, builder=build)])
    monkeypatch.setattr(main, "local_provider_from_config", lambda *_: Provider())
    monkeypatch.setattr(main, "_source_health", lambda *_: pd.DataFrame())
    options = dict(root=tmp_path, project_root=project, strategy_ids=[sid], config=config,
                   history_start="2026-11-01", output_root=tmp_path, run_id="synthetic",
                   capital_base_cny=1_000_000, account_execution=True)
    first = main.run_paper_daily(trade_date="2026-12-07", **options)
    import hashlib
    import json

    trace_path = first / "pre_sizing_signals.parquet"
    trace = pd.read_parquet(trace_path)
    assert trace["sizing_status"].tolist() == ["kept"]
    manifest = json.loads((first / "manifest.json").read_text())
    assert manifest["artifacts"][trace_path.name] == hashlib.sha256(trace_path.read_bytes()).hexdigest()
    order = pd.read_parquet(first / "netted_orders.parquet").iloc[0]
    assert order["action"] == "BUY"
    assert order["order_shares"] == 400
    second = main.run_paper_daily(trade_date="2026-12-08", **options)
    fill = pd.read_parquet(second / "fills.parquet").iloc[0]
    pnl = pd.read_parquet(second / "portfolio_daily_pnl.parquet").iloc[0]
    assert fill["filled_shares"] == order["order_shares"]
    assert pd.read_parquet(second / "holdings.parquet")["shares"].sum() == 400
    assert pd.read_parquet(second / "daily_pnl.parquet")["portfolio_contribution"].sum() == pytest.approx(pnl["net_return"])
    assert "Today Net Return</div><div class=\"value\">-0.0008%" in (second / "paper_report.html").read_text()
    assert main.run_paper_daily(trade_date="2026-12-08", **options) == second


def test_blocked_sale_does_not_free_industry_budget() -> None:
    from short_alpha_admission.config.runtime import PortfolioRiskConfig

    old, new = "sh.600001", "sh.600002"
    dates = pd.to_datetime(["2026-12-07", "2026-12-08"])
    prices = pd.DataFrame([
        (code, day, 10.0, 10.0, 10.0, 0 if code == old and day == dates[1] else 1_000_000,
         50_000_000, 11.0, 9.0, False)
        for code in (old, new) for day in dates
    ], columns=[
        "stock_code", "trade_date", "open", "vwap", "close", "volume", "amount_cny",
        "up_limit", "down_limit", "is_st_static",
    ])
    prior = pd.DataFrame([{
        "stock_code": old, "industry": "Battery", "strategy_id": "a", "strategy_version": "v1",
        "tranche_id": "old", "signal_date": pd.Timestamp("2026-12-03"), "entry_date": pd.Timestamp("2026-12-04"),
        "shares": 5000, "entry_price": 10.0, "mark_price": 10.0, "peak_close": 10.0, "exit_due": True,
        "day_index": 1, "hold_days": 3, "capital_base_cny": 100_000.0, "portfolio_weight": 0.5,
    }])
    targets = pd.DataFrame([{"stock_code": new, "industry": "Battery", "feasible_weight": 0.5}])
    allocations = targets.rename(columns={"feasible_weight": "feasible_portfolio_weight"}).assign(
        strategy_id="a", strategy_version="v1", tranche_id="new",
        signal_date=dates[0], hold_days=3, capital_base_cny=100_000.0,
    )
    orders = plan_account(
        targets, prior, {old: 10.0, new: 10.0}, equity=100_000.0,
        signal_date="2026-12-07", entry_date=dates[1], block_b_share=False, block_star_board=False,
    )
    config = ExecutionConfig(capital_base_cny=100_000.0, min_amount_cny=0, one_way_cost=0.0)
    risk = PortfolioRiskConfig(max_total_weight=1.0, max_single_name_weight=1.0, max_industry_weight=0.5)
    holdings, _, fills, account = settle_account(
        orders, allocations, prior, prices, prices[["trade_date"]], config, date="2026-12-08", cash=50_000.0, risk=risk,
    )
    assert list(holdings["stock_code"]) == [old]
    assert fills.set_index("stock_code")["reject_reason"].to_dict() == {
        old: "SUSPENDED", new: "ACCOUNT_RISK_LIMIT",
    }
    assert account["cash_cny"] == 50_000.0


def test_settle_account_corporate_action_dividend_reconciles_equity_and_avoids_false_stop() -> None:
    code = "sh.600001"
    dates = pd.to_datetime(["2026-12-07", "2026-12-08"])
    # 10% cash dividend on Dec 8: raw close drops 10.0 -> 9.0, true ex-div pct_change = +1.0%
    prices = pd.DataFrame([
        (code, dates[0], 10.0, 10.0, 10.0, 1_000_000, 50_000_000.0, 11.0, 9.0, False, 0.0),
        (code, dates[1], 9.0, 9.0, 9.0, 1_000_000, 50_000_000.0, 9.9, 8.1, False, 1.0),
    ], columns=[
        "stock_code", "trade_date", "open", "vwap", "close", "volume", "amount_cny",
        "up_limit", "down_limit", "is_st_static", "pct_change",
    ])
    prior = pd.DataFrame([{
        "stock_code": code, "industry": "Bank", "strategy_id": "a", "strategy_version": "v1",
        "tranche_id": "lot1", "signal_date": pd.Timestamp("2026-12-03"), "entry_date": pd.Timestamp("2026-12-04"),
        "shares": 5000, "entry_price": 10.0, "mark_price": 10.0, "peak_close": 10.0, "exit_due": False,
        "day_index": 1, "hold_days": 10, "capital_base_cny": 100_000.0, "portfolio_weight": 0.5,
    }])
    config = ExecutionConfig(
        capital_base_cny=100_000.0, min_amount_cny=0, one_way_cost=0.0,
        stop_loss_pct=0.05, trailing_stop_pct=0.05,
    )
    holdings, strategy, _, account = settle_account(
        pd.DataFrame(), pd.DataFrame(), prior, prices, prices[["trade_date"]],
        config, date="2026-12-08", cash=50_000.0,
    )
    # Effective close = 10.10 -> corp_cash = 5000 * (10.10 - 9.00) = 5,500; gross = 5000 * 0.10 = +500
    assert account["cash_cny"] == pytest.approx(55_500.0)
    assert account["equity_cny"] == pytest.approx(100_500.0)
    assert account["net_return"] == pytest.approx(0.005)
    assert strategy["net_return"].iloc[0] == pytest.approx(0.005)
    assert bool(holdings["exit_due"].iloc[0]) is False


def test_settle_account_respects_per_lot_stop_loss_and_trailing_stop() -> None:
    dates = pd.to_datetime(["2026-12-07", "2026-12-08"])
    prices = pd.DataFrame([
        ("sh.600001", dates[0], 10.0, 10.0, 10.0, 1_000_000, 50_000_000.0, 11.0, 9.0, False, 0.0),
        ("sh.600001", dates[1], 8.5, 8.5, 8.5, 1_000_000, 50_000_000.0, 11.0, 8.0, False, -15.0),
        ("sh.600002", dates[0], 10.0, 10.0, 10.0, 1_000_000, 50_000_000.0, 11.0, 9.0, False, 0.0),
        ("sh.600002", dates[1], 8.5, 8.5, 8.5, 1_000_000, 50_000_000.0, 11.0, 8.0, False, -15.0),
        ("sh.600003", dates[0], 10.0, 10.0, 10.0, 1_000_000, 50_000_000.0, 11.0, 9.0, False, 0.0),
        ("sh.600003", dates[1], 10.2, 10.2, 10.2, 1_000_000, 50_000_000.0, 12.0, 8.0, False, 2.0),
    ], columns=[
        "stock_code", "trade_date", "open", "vwap", "close", "volume", "amount_cny",
        "up_limit", "down_limit", "is_st_static", "pct_change",
    ])
    prior = pd.DataFrame([
        {
            "stock_code": "sh.600001", "industry": "Bank", "strategy_id": "val_lowvol_liquid_20d_v1",
            "strategy_version": "v1", "tranche_id": "lot_stop", "signal_date": pd.Timestamp("2026-12-03"),
            "entry_date": pd.Timestamp("2026-12-04"), "shares": 1000, "entry_price": 10.0, "mark_price": 10.0,
            "peak_close": 10.0, "exit_due": False, "day_index": 1, "hold_days": 20, "capital_base_cny": 100_000.0,
            "portfolio_weight": 0.1, "stop_loss_pct": 0.12, "trailing_stop_pct": 0.15,
        },
        {
            "stock_code": "sh.600002", "industry": "Bank", "strategy_id": "csi500_ind_pv_val_20d_v1",
            "strategy_version": "v1", "tranche_id": "lot_nostop", "signal_date": pd.Timestamp("2026-12-03"),
            "entry_date": pd.Timestamp("2026-12-04"), "shares": 1000, "entry_price": 10.0, "mark_price": 10.0,
            "peak_close": 10.0, "exit_due": False, "day_index": 1, "hold_days": 20, "capital_base_cny": 100_000.0,
            "portfolio_weight": 0.1, "stop_loss_pct": 0.0, "trailing_stop_pct": 0.0,
        },
        {
            "stock_code": "sh.600003", "industry": "Tech", "strategy_id": "small_val_lowvol_rev_20d_v1",
            "strategy_version": "v1", "tranche_id": "lot_trail", "signal_date": pd.Timestamp("2026-12-03"),
            "entry_date": pd.Timestamp("2026-12-04"), "shares": 1000, "entry_price": 10.0, "mark_price": 10.0,
            "peak_close": 12.5, "exit_due": False, "day_index": 1, "hold_days": 20, "capital_base_cny": 100_000.0,
            "portfolio_weight": 0.1, "stop_loss_pct": 0.12, "trailing_stop_pct": 0.15,
        },
    ])
    # Account default has 0% stop-loss; per-lot card stops must still trigger independently
    config = ExecutionConfig(
        capital_base_cny=100_000.0, min_amount_cny=0, one_way_cost=0.0,
        stop_loss_pct=0.0, trailing_stop_pct=0.0,
    )
    holdings, _, _, _ = settle_account(
        pd.DataFrame(), pd.DataFrame(), prior, prices, prices[["trade_date"]],
        config, date="2026-12-08", cash=70_000.0,
    )
    exit_by_lot = holdings.set_index("tranche_id")["exit_due"].astype(bool).to_dict()
    assert exit_by_lot["lot_stop"] is True
    assert exit_by_lot["lot_nostop"] is False
    # 10.2 / 12.5 - 1 = -18.4% <= -15% trailing stop
    assert exit_by_lot["lot_trail"] is True


def test_concentrate_signals_for_capital_filters_unaffordable_and_balances_industries() -> None:
    from short_alpha_admission.paper.rebalance import concentrate_signals_for_capital

    signals = pd.DataFrame([
        {"signal_date": pd.Timestamp("2026-12-11"), "stock_code": "sh.600519", "score": 9.9, "target_weight": 0.1, "industry": "白酒"},
        {"signal_date": pd.Timestamp("2026-12-11"), "stock_code": "sh.600001", "score": 8.0, "target_weight": 0.1, "industry": "银行"},
        {"signal_date": pd.Timestamp("2026-12-11"), "stock_code": "sh.600002", "score": 7.9, "target_weight": 0.1, "industry": "银行"},
        {"signal_date": pd.Timestamp("2026-12-11"), "stock_code": "sh.600003", "score": 7.8, "target_weight": 0.1, "industry": "银行"},
        {"signal_date": pd.Timestamp("2026-12-11"), "stock_code": "sh.600010", "score": 7.5, "target_weight": 0.1, "industry": "医药"},
        {"signal_date": pd.Timestamp("2026-12-11"), "stock_code": "sh.600020", "score": 7.2, "target_weight": 0.1, "industry": "电力"},
        {"signal_date": pd.Timestamp("2026-12-11"), "stock_code": "sh.600030", "score": 7.0, "target_weight": 0.1, "industry": "化工"},
        {"signal_date": pd.Timestamp("2026-12-11"), "stock_code": "sh.600040", "score": 6.8, "target_weight": 0.1, "industry": "机械"},
    ])
    ref_prices = {
        "sh.600519": 1500.0,  # 100 shares = 150,000 CNY >> 7,000 slot budget -> must be filtered out
        "sh.600001": 12.0, "sh.600002": 15.0, "sh.600003": 18.0,
        "sh.600010": 25.0, "sh.600020": 9.0, "sh.600030": 14.0, "sh.600040": 22.0,
    }
    # Sleeve budget = 35,000 CNY (7% of 500k), min_position = 7,000 -> 5 names
    out = concentrate_signals_for_capital(
        signals,
        sleeve_budget_cny=35_000.0,
        min_position_notional_cny=7_000.0,
        reference_prices=ref_prices,
    )
    assert len(out) == 5
    assert "sh.600519" not in set(out["stock_code"])
    # Round-robin picks 1 from each of the 5 affordable industries instead of 3 banks
    assert out["industry"].nunique() == 5
    # Preserves original total target_weight (0.80 in this sparse example)
    assert out["target_weight"].sum() == pytest.approx(0.80)


def test_settle_account_stock_split_adjusts_shares_and_reconciles_equity() -> None:
    code = "sh.600001"
    dates = pd.to_datetime(["2026-12-07", "2026-12-08"])
    # 10-for-10 stock split: raw close 20.0 -> 10.0, true ex-rights pct_change = +2.0% -> close=10.20
    prices = pd.DataFrame([
        (code, dates[0], 20.0, 20.0, 20.0, 1_000_000, 50_000_000.0, 22.0, 18.0, False, 0.0),
        (code, dates[1], 10.2, 10.2, 10.2, 1_000_000, 50_000_000.0, 11.0, 9.0, False, 2.0),
    ], columns=[
        "stock_code", "trade_date", "open", "vwap", "close", "volume", "amount_cny",
        "up_limit", "down_limit", "is_st_static", "pct_change",
    ])
    prior = pd.DataFrame([{
        "stock_code": code, "industry": "Bank", "strategy_id": "a", "strategy_version": "v1",
        "tranche_id": "lot1", "signal_date": pd.Timestamp("2026-12-03"), "entry_date": pd.Timestamp("2026-12-04"),
        "shares": 1000, "entry_price": 20.0, "mark_price": 20.0, "peak_close": 20.0, "exit_due": False,
        "day_index": 1, "hold_days": 20, "capital_base_cny": 100_000.0, "portfolio_weight": 0.2,
    }])
    config = ExecutionConfig(
        capital_base_cny=100_000.0, min_amount_cny=0, one_way_cost=0.0,
        stop_loss_pct=0.12, trailing_stop_pct=0.15,
    )
    holdings, strategy, _, account = settle_account(
        pd.DataFrame(), pd.DataFrame(), prior, prices, prices[["trade_date"]],
        config, date="2026-12-08", cash=80_000.0,
    )
    # Stock split doubles shares 1000 -> 2000 instead of dumping ¥10,200 into cash
    assert int(holdings["shares"].iloc[0]) == 2000
    assert float(holdings["entry_price"].iloc[0]) == pytest.approx(10.0)
    assert account["cash_cny"] == pytest.approx(80_000.0, abs=1e-6)
    assert account["equity_cny"] == pytest.approx(100_400.0)
    assert account["net_return"] == pytest.approx(0.004)
    assert bool(holdings["exit_due"].iloc[0]) is False
    assert strategy["net_return"].iloc[0] == pytest.approx(0.004)


def test_settle_account_applies_min_commission_cny_and_reconciles() -> None:
    code = "sh.600001"
    dates = pd.to_datetime(["2026-12-07", "2026-12-08"])
    prices = pd.DataFrame([
        (code, dates[0], 10.0, 10.0, 10.0, 1_000_000, 50_000_000.0, 11.0, 9.0, False, 0.0),
        (code, dates[1], 10.0, 10.0, 10.0, 1_000_000, 50_000_000.0, 11.0, 9.0, False, 0.0),
    ], columns=[
        "stock_code", "trade_date", "open", "vwap", "close", "volume", "amount_cny",
        "up_limit", "down_limit", "is_st_static", "pct_change",
    ])
    # ¥2,000 order: proportional 15bp = ¥3.00, must floor at min_commission_cny = ¥5.00
    config = ExecutionConfig(
        capital_base_cny=100_000.0, min_amount_cny=0, one_way_cost=0.0015, min_commission_cny=5.0,
    )
    target = pd.DataFrame([{"stock_code": code, "industry": "", "feasible_weight": 0.02}])
    allocations = pd.DataFrame([{
        "stock_code": code, "strategy_id": "a", "strategy_version": "v1", "tranche_id": "t1",
        "signal_date": dates[0], "hold_days": 10, "capital_base_cny": 100_000.0,
        "feasible_portfolio_weight": 0.02, "industry": "",
    }])
    from short_alpha_admission.config.runtime import PortfolioRiskConfig

    plan = plan_account(
        target, pd.DataFrame(), {code: 10.0}, equity=100_000.0,
        signal_date="2026-12-07", entry_date=dates[1], block_b_share=True, block_star_board=False,
    )
    risk = PortfolioRiskConfig(max_total_weight=0.8, max_single_name_weight=0.1, max_industry_weight=0.25)
    holdings, strategy, fills, account = settle_account(
        plan, allocations, pd.DataFrame(), prices, prices[["trade_date"]],
        config, date="2026-12-08", cash=100_000.0, risk=risk,
    )
    # Missing industry falls back to UNCLASSIFIED instead of rejecting order
    assert int(holdings["shares"].iloc[0]) == 200
    assert float(fills["fee_cny"].iloc[0]) == pytest.approx(5.0)
    assert account["fees_cny"] == pytest.approx(5.0)
    assert account["cash_cny"] == pytest.approx(97_995.0)
    assert account["equity_cny"] == pytest.approx(99_995.0)
    assert strategy["portfolio_contribution"].sum() == pytest.approx(account["net_return"])


def test_concentrate_signals_strict_star_affordability_and_incumbent_preservation() -> None:
    from short_alpha_admission.paper.rebalance import concentrate_signals_for_capital

    signals = pd.DataFrame([
        {"signal_date": pd.Timestamp("2026-12-11"), "stock_code": "sh.688390", "score": 9.9, "target_weight": 0.2, "industry": "光伏"},
        {"signal_date": pd.Timestamp("2026-12-11"), "stock_code": "sh.600001", "score": 8.0, "target_weight": 0.2, "industry": "银行"},
        {"signal_date": pd.Timestamp("2026-12-11"), "stock_code": "sh.600002", "score": 7.8, "target_weight": 0.2, "industry": "医药"},
        {"signal_date": pd.Timestamp("2026-12-11"), "stock_code": "sh.600003", "score": 7.5, "target_weight": 0.2, "industry": "电力"},
        {"signal_date": pd.Timestamp("2026-12-11"), "stock_code": "sh.600004", "score": 7.2, "target_weight": 0.2, "industry": "化工"},
        {"signal_date": pd.Timestamp("2026-12-11"), "stock_code": "sh.600005", "score": 6.0, "target_weight": 0.2, "industry": "机械"},
    ])
    ref_prices = {
        "sh.688390": 39.91,  # 200 STAR shares = ¥7,982 > ¥7,500 * 0.98 -> must be filtered out!
        "sh.600001": 10.0, "sh.600002": 12.0, "sh.600003": 8.0, "sh.600004": 15.0, "sh.600005": 9.0,
    }
    # Sleeve budget = 30,000 CNY, min_position = 7,000 -> max_names = 4, slot_budget = 7,500
    out = concentrate_signals_for_capital(
        signals,
        sleeve_budget_cny=30_000.0,
        min_position_notional_cny=7_000.0,
        reference_prices=ref_prices,
        incumbent_codes={"sh.600005"},
    )
    codes = set(out["stock_code"])
    assert len(out) == 4
    assert "sh.688390" not in codes
    # Existing incumbent sh.600005 preserved despite lower rank to prevent churn
    assert "sh.600005" in codes


def test_plan_account_suppresses_dust_buy_but_allows_full_liquidation() -> None:
    # Dust buy ¥1,500 (< ¥2,500 min_order_notional_cny) -> HOLD / BELOW_MIN_ORDER_NOTIONAL
    dust_buy = plan_account(
        pd.DataFrame([{"stock_code": "sh.600001", "industry": "Bank", "feasible_weight": 0.015}]),
        pd.DataFrame(),
        {"sh.600001": 10.0},
        equity=100_000.0,
        signal_date="2026-12-11",
        entry_date=pd.Timestamp("2026-12-14"),
        block_b_share=True,
        block_star_board=False,
        min_order_notional_cny=2_500.0,
    )
    assert dust_buy[["action", "reason", "order_shares"]].iloc[0].tolist() == [
        "HOLD", "BELOW_MIN_ORDER_NOTIONAL", 0.0,
    ]

    # Full liquidation of ¥1,500 position -> MUST still SELL!
    small_holding = pd.DataFrame([{
        "stock_code": "sh.600001", "industry": "Bank", "strategy_id": "a", "strategy_version": "v1",
        "tranche_id": "t1", "signal_date": pd.Timestamp("2026-12-01"), "entry_date": pd.Timestamp("2026-12-02"),
        "shares": 150, "entry_price": 10.0, "mark_price": 10.0, "peak_close": 10.0, "exit_due": True,
        "day_index": 10, "hold_days": 10, "capital_base_cny": 100_000.0, "portfolio_weight": 0.015,
    }])
    full_sell = plan_account(
        pd.DataFrame(),
        small_holding,
        {"sh.600001": 10.0},
        equity=100_000.0,
        signal_date="2026-12-11",
        entry_date=pd.Timestamp("2026-12-14"),
        block_b_share=True,
        block_star_board=False,
        min_order_notional_cny=2_500.0,
    )
    assert full_sell[["action", "order_shares"]].iloc[0].tolist() == ["SELL", 150.0]


def test_stop_loss_does_not_resurrect_via_internal_transfer(tmp_path, monkeypatch) -> None:
    from dataclasses import replace
    from pathlib import Path

    from short_alpha_admission.contracts.signals import normalise_signals
    from short_alpha_admission.paper import main
    from short_alpha_admission.plugins.configs import run_config

    project = Path(__file__).resolve().parents[1]
    config = run_config("live_low_turnover_50w_v1", project_root=project)
    sid = "val_lowvol_liquid_20d_v1"  # card stop_loss_pct=0.12
    codes = [f"sh.{600001 + i:06d}" for i in range(25)]
    crash_code = codes[0]
    spec = main.resolve_registry(project, [sid])[0]

    def build(_root, _start, end, *, data_provider):
        # Always ranks sh.600001 #1 every single day (simulating value trap after -15% drop)
        frame = pd.DataFrame([
            {"signal_date": end, "stock_code": c, "score": 100.0 - idx}
            for idx, c in enumerate(codes)
        ])
        return normalise_signals(frame, sid, spec.version, spec.hold_days, "test", "test", "test"), pd.DataFrame()

    crash_px_by_day = {
        pd.Timestamp("2026-12-07"): 10.0,
        pd.Timestamp("2026-12-08"): 10.0,  # Day 2 entry @ 10.0
        pd.Timestamp("2026-12-09"): 8.5,   # Day 3 crashes -15% -> triggers 12% STOP_LOSS!
        pd.Timestamp("2026-12-10"): 8.5,   # Day 4 executes SELL & enforces cooldown!
    }

    class Provider:
        def read(self, dataset, request):
            dates = pd.bdate_range(request.start, request.end)
            if dataset == "trade_calendar":
                return pd.DataFrame({"trade_date": dates, "is_open": 1})
            req_codes = request.stock_codes or codes
            rows = []
            for dt in dates:
                for c in req_codes:
                    px = crash_px_by_day.get(dt, 10.0) if c == crash_code else 10.0
                    rows.append({"trade_date": dt, "stock_code": c, "px": px})
            frame = pd.DataFrame(rows)
            if dataset == "stock_daily":
                px = frame["px"]
                return frame.drop(columns=["px"]).assign(
                    open=px, close=px, vwap=px, volume_shares=1_000_000, amount_cny=50_000_000,
                )
            if dataset == "stk_limit":
                px = frame["px"]
                return frame.drop(columns=["px"]).assign(up_limit=px * 1.2, down_limit=px * 0.7)
            if dataset == "st_flags_pit":
                return frame.drop(columns=["px"]).assign(is_st_pit=False)
            if dataset == "industry_pit":
                return frame.drop(columns=["px"]).assign(
                    industry_l2=frame["stock_code"].map(lambda s: f"Ind_{int(s[-2:]) % 7}")
                )
            raise AssertionError(dataset)

        def snapshot(self):
            return {}

    monkeypatch.setattr(main, "resolve_registry", lambda *_: [replace(spec, builder=build)])
    monkeypatch.setattr(main, "local_provider_from_config", lambda *_: Provider())
    monkeypatch.setattr(main, "_source_health", lambda *_: pd.DataFrame())
    options = dict(
        root=tmp_path, project_root=project, strategy_ids=[sid], config=config,
        history_start="2026-11-01", output_root=tmp_path, run_id="stop_test",
        capital_base_cny=500_000, account_execution=True,
    )
    main.run_paper_daily(trade_date="2026-12-07", **options)
    main.run_paper_daily(trade_date="2026-12-08", **options)
    day3 = main.run_paper_daily(trade_date="2026-12-09", **options)
    h3 = pd.read_parquet(day3 / "holdings.parquet")
    o3 = pd.read_parquet(day3 / "netted_orders.parquet")
    crash_h3 = h3[h3["stock_code"] == crash_code]
    crash_o3 = o3[o3["stock_code"] == crash_code]
    assert crash_h3["exit_reason"].iloc[0] == "STOP_LOSS"
    # MUST issue a SELL order — NOT HOLD / INTERNAL_TRANSFER!
    assert crash_o3[["action", "order_shares"]].iloc[0].tolist() == ["SELL", int(crash_h3["shares"].iloc[0])]

    day4 = main.run_paper_daily(trade_date="2026-12-10", **options)
    h4 = pd.read_parquet(day4 / "holdings.parquet")
    o4 = pd.read_parquet(day4 / "netted_orders.parquet")
    assert crash_code not in set(h4["stock_code"])
    # Cooldown prevents immediate re-buying the stopped-out stock on Day 4
    crash_o4 = o4[o4["stock_code"] == crash_code]
    assert crash_o4.empty or crash_o4["action"].iloc[0] != "BUY"


