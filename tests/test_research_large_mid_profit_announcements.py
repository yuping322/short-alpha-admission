import importlib
from pathlib import Path

import pandas as pd
import pytest

from scripts import research_large_mid_alpha as research


def test_first_release_uses_the_earlier_available_comparators(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    mod = importlib.import_module("research_large_mid_profit_announcements")
    income = pd.DataFrame({
        "ts_code": ["600001.SH"] * 6,
        "end_date": ["20230331", "20230630", "20230630", "20240331", "20240630", "20240630"],
        "known_date": ["20230425", "20230825", "20241001", "20240425", "20240824", "20241010"],
        "revenue": [100, 240, 900, 110, 270, 1000],
        "oper_cost": [50, 130, 130, 60, 140, 500],
    })
    assets = pd.DataFrame({
        "ts_code": ["600001.SH"] * 2,
        "end_date": ["20240331", "20240630"],
        "known_date": ["20240425", "20240824"],
        "total_assets": [200, 300],
    })
    events = mod.first_reports(
        {"income_vip": income, "balancesheet_vip": assets},
        ["20240823", "20240826", "20240827", "20241011"],
    )
    assert len(events) == 1
    row = events.iloc[0]
    assert row.trade_date == "20240826"
    assert row.announced_date == "20240824"
    assert row.gross_profit == pytest.approx(80)
    assert row.gross_improvement == pytest.approx((80 - 60) / 200)


def test_events_use_remaining_risk_capacity_in_score_order():
    fills = research.cap_event_buys(
        pd.Series({"A": 20, "B": 20, "C": 20, "D": 20}),
        pd.Series({"Existing": 120}),
        pd.Series({"Existing": "tech", "A": "tech", "B": "tech", "C": "health"}),
        mark=1000.0, equity_weight=.17, industry_limit=.15,
    )
    assert fills.to_dict() == {"A": 20.0, "B": 10.0, "C": 20.0, "D": 0.0}


def test_daily_event_plan_enters_after_signal_and_exits_at_age_40():
    dates = pd.bdate_range("2024-03-01", periods=43).strftime("%Y%m%d").tolist()
    stock = "600001.SH"
    keys = pd.MultiIndex.from_product([dates, [stock]], names=["trade_date", "ts_code"])
    market = pd.DataFrame({
        "st": False, "can_sell_open": True, "can_buy_open": True,
        "overnight_factor": 1.0, "intraday_factor": 1.0, "price_factor": 1.0,
        "amount": 2_000_000, "prev_amount_20": 2_000_000_000.0,
    }, index=keys)
    pool = pd.DataFrame({
        "ts_code": stock, "l1_code": "801010.SI", "l1_name": "农林牧渔", "total_mv": 1_000_000,
    }, index=pd.Index(dates, name="trade_date"))
    plans = research.EventAllocations({dates[0]: {stock: .02}, dates[20]: {stock: .02}}, .15)
    budget = research.PortfolioTarget(None, .85, 6)
    daily, trades, _ = research.replay(
        pool, market, dates, "price_confirmed", None, fee=0, portfolio=budget,
        entry_model="next_open", event_allocations=plans,
    )
    assert daily.positions.iloc[:3].tolist() == [0, 1, 1]
    assert trades.loc[trades.bought.gt(0), "trade_date"].tolist() == [dates[1]]
    assert trades.loc[trades.sold.gt(0), "trade_date"].tolist() == [dates[41]]
