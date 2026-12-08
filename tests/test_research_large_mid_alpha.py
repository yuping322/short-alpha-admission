import pandas as pd
import pytest

from scripts import research_large_mid_alpha as research
from scripts.research_large_mid_alpha import DIRECTIONS, FIN_FIELDS, fin_snapshot, replay, score_candidates


def test_financial_revision_is_only_used_after_announcement_day():
    periods = pd.period_range("2021Q1", "2023Q4", freq="Q")
    dates = [p.end_time.strftime("%Y%m%d") for p in periods]
    known = [(p.end_time + pd.Timedelta(days=15)).strftime("%Y%m%d") for p in periods]
    vintage = {}
    for table, fields in FIN_FIELDS.items():
        vintage[table] = pd.DataFrame({
            "ts_code": "600000.SH",
            "end_date": dates,
            "known_date": known,
            **{
                col: 100 + 10 * periods.quarter if table == "balancesheet_vip" else 10.0 * periods.quarter
                for col in fields
            },
        })
    cash = vintage["cashflow_vip"]
    cash["c_pay_acq_const_fiolta"] = 4.0 * periods.quarter
    revision = cash.iloc[[-1]].assign(known_date="20240301", n_cashflow_act=60.0)
    vintage["cashflow_vip"] = pd.concat([cash, revision], ignore_index=True)
    assert fin_snapshot(vintage, "20240301").fcf.iloc[0] == pytest.approx(24)
    assert fin_snapshot(vintage, "20240304").fcf.iloc[0] == pytest.approx(44)


def test_pv_value_scores_are_independent_of_other_industries():
    rows = pd.DataFrame({
        "ts_code": list("ABCDEF"),
        "l1_code": ["A"] * 3 + ["B"] * 3,
        "eligible": True,
        "amount_20": 30_000_000,
        "return_60_skip5": [.03, .02, .01, .2, .1, .4],
        "amount_ratio": [1.1, .9, 1.0, 2.0, 1.3, .6],
        "pe_ttm": [10, 20, 30, 40, 50, 60],
        "pb": [1, 2, 3, 4, 5, 6],
    })
    before = score_candidates(rows, DIRECTIONS[2]).set_index("ts_code").score.loc[list("ABC")]
    rows.loc[rows.l1_code.eq("B"), ["return_60_skip5", "pe_ttm", "pb"]] *= 100
    after = score_candidates(rows, DIRECTIONS[2]).set_index("ts_code").score.loc[list("ABC")]
    pd.testing.assert_series_equal(before, after)


def test_sector_scoring_leaves_budget_in_cash_without_a_complete_industry():
    rows = pd.DataFrame({
        "ts_code": ["A", "B"], "l1_code": "A", "eligible": True, "amount_20": 30_000_000,
        "gross_profitability": [.12, .09], "negative_asset_growth": [.01, -.02],
    })
    assert score_candidates(rows, "sw1_profitability_investment").score.empty


def test_industry_classification_follows_the_historical_schema(monkeypatch):
    def intervals(_root, *, legacy):
        return pd.DataFrame({
            "ts_code": ["A", "B"], "l1_name": ["industry", "other"],
            "in_date": ["20210101", "20210101"], "out_date": [None, "20211210"],
            "l1_code": ["legacy", "old"] if legacy else ["current", "ended"],
        })

    monkeypatch.setattr(research, "industry_intervals", intervals)
    panel = pd.DataFrame({"trade_date": ["20211210", "20211213", "20211210"], "ts_code": ["A", "A", "B"]})
    matched = research.add_industry(None, panel).l1_code
    assert matched[:2].tolist() == ["legacy", "current"]
    assert pd.isna(matched.iloc[2])


def test_rebalance_sells_after_40_sessions_and_retries_a_blocked_exit():
    dates = pd.bdate_range("2024-03-01", periods=44).strftime("%Y%m%d").tolist()
    symbols = ["600001.SH", "600002.SH"]
    keys = pd.MultiIndex.from_product([dates, symbols], names=["trade_date", "ts_code"])
    market = pd.DataFrame({
        "st": False, "can_sell": True, "can_buy": True, "price_factor": 1.0,
        "amount": 2_000_000, "prev_amount_20": 2_000_000_000.0,
    }, index=keys)
    market.loc[(dates[41], symbols[0]), "can_sell"] = False
    pool = pd.DataFrame({
        "eligible": True, "amount_20": 1_000_000_000, "l1_code": "801010.SI",
        "l1_name": "农林牧渔", "total_mv": 1_000_000, "vol_60": .02,
        "dv_ttm": [5, 2] * len(dates),
    }, index=keys).reset_index().set_index("trade_date")
    financial = pd.DataFrame({"ts_code": symbols, "fcf": [1_000_000, 500_000]})
    _, trades, holdings = replay(pool, market, dates, DIRECTIONS[0], dict.fromkeys(dates[::20], financial), .002)
    assert set(holdings.loc[holdings.trade_date.eq(dates[1]), "ts_code"]) == {symbols[0]}
    assert trades.loc[trades.trade_date.eq(dates[41]), "sold"].sum() == 0
    exit_row = trades.loc[trades.trade_date.eq(dates[42])].set_index("ts_code")
    assert exit_row.loc[symbols[0], "sold"] > 0
    assert symbols[0] not in set(holdings.loc[holdings.trade_date.eq(dates[42]), "ts_code"])


def test_constituents_change_on_effective_session_and_reconcile_to_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(research, "POOLS", {"000300.SH": ("H00300.CSI", 2)})
    weight_dir = tmp_path / "index_weight"
    weight_dir.mkdir()
    snapshot = pd.DataFrame({
        "trade_date": ["20240229", "20240229", "20240329", "20240329"],
        "con_code": ["A", "B", "A", "C"],
    })
    snapshot.to_parquet(weight_dir / "000300.SH_snapshots.parquet", index=False)
    dates = ["20240229", "20240301", "20240304", "20240329"]
    event_file = tmp_path / "events.csv"
    events = pd.DataFrame({
        "index_code": ["000300.SH", "000300.SH"], "effective_date": ["20240304", "20240401"],
        "announced_date": ["20240301", "20240327"], "removed": ["B", "C"], "added": ["C", "D"],
    })
    events.to_csv(event_file, index=False)
    members = research.constituent_history(tmp_path, event_file, dates)
    assert set(members.loc[members.trade_date.eq("20240301"), "ts_code"]) == {"A", "B"}
    assert set(members.loc[members.trade_date.eq("20240304"), "ts_code"]) == {"A", "C"}
    events.iloc[:0].to_csv(event_file, index=False)
    with pytest.raises(ValueError, match="fails membership reconciliation"):
        research.constituent_history(tmp_path, event_file, dates)


def test_rolling_budget_scales_buys_including_etf_but_prioritizes_risk_exits():
    dates = ["20240301", "20240304", "20240305"]
    stock, etf = "600001.SH", "510500.SH"
    keys = pd.MultiIndex.from_product([dates, [stock, etf]], names=["trade_date", "ts_code"])
    market = pd.DataFrame({
        "st": False, "can_sell": True, "can_buy": True, "price_factor": 1.0,
        "amount": 2_000_000, "prev_amount_20": 2_000_000_000.0,
    }, index=keys)
    market.loc[(dates[2], stock), "st"] = True
    pool = pd.DataFrame({
        "ts_code": stock, "eligible": True, "amount_20": 1_000_000_000, "l1_code": "801010.SI",
        "l1_name": "农林牧渔", "total_mv": 1_000_000, "vol_60": .02, "dv_ttm": 5, "fcf": 500_000,
    }, index=pd.Index(dates, name="trade_date"))
    cfg = research.PortfolioTarget(etf, equity_weight=.75, rolling_turnover_limit=.40)
    daily, trades, positions = replay(pool, market, dates, DIRECTIONS[0], None, .002, cfg)
    assert daily.loc[dates[1], "buy_turnover"] / 2 == pytest.approx(.40)
    assert trades.loc[trades.trade_date.eq(dates[1]), "bought"].sum() == pytest.approx(8_000_000)
    assert daily.loc[dates[2], "sell_turnover"] > 0
    assert positions.loc[positions.trade_date.eq(dates[2]), "execution_ts_code"].tolist() == [etf]


def test_security_rename_reconciles_old_official_and_current_vendor_code(tmp_path, monkeypatch):
    monkeypatch.setattr(research, "POOLS", {"000905.SH": ("H00905.CSI", 1)})
    weights = tmp_path / "index_weight"
    weights.mkdir()
    old, new, _ = research.CODE_CHANGE
    pd.DataFrame({
        "trade_date": ["20240229", "20240329"], "con_code": ["A", new],
    }).to_parquet(weights / "000905.SH_snapshots.parquet", index=False)
    events = tmp_path / "events.csv"
    pd.DataFrame({
        "index_code": ["000905.SH"], "effective_date": ["20240304"],
        "announced_date": ["20240301"], "removed": ["A"], "added": [old],
    }).to_csv(events, index=False)
    actual = research.constituent_history(tmp_path, events, ["20240301", "20240304", "20240329"])
    assert actual.ts_code.tolist() == ["A", new, new]


def test_open_entry_captures_only_the_intraday_return_on_entry_day():
    dates = ["20240301", "20240304", "20240305"]
    stock = "600001.SH"
    keys = pd.MultiIndex.from_product([dates, [stock]], names=["trade_date", "ts_code"])
    market = pd.DataFrame({
        "st": False, "can_sell_open": True, "can_buy_open": True,
        "overnight_factor": [1.0, 1.30, 0.95], "intraday_factor": [1.0, 1.10, 1.02],
        "price_factor": [1.0, 1.43, 0.969],
        "amount": 2_000_000, "prev_amount_20": 2_000_000_000.0,
    }, index=keys)
    pool = pd.DataFrame({
        "ts_code": stock, "eligible": True, "amount_20": 1_000_000_000, "l1_code": "801010.SI",
        "l1_name": "农林牧渔", "total_mv": 1_000_000, "vol_60": .02, "dv_ttm": 5, "fcf": 500_000,
    }, index=pd.Index(dates, name="trade_date"))
    daily, _, _ = replay(pool, market, dates, DIRECTIONS[0], None, fee=0, entry_model="next_open")
    assert daily.net_return.to_list() == pytest.approx([0, .10, -.031])


def test_staggered_positions_neither_rebuy_expiring_names_nor_trim_live_cohorts():
    dates = pd.bdate_range("2024-03-01", periods=42).strftime("%Y%m%d").tolist()
    symbols = ["600001.SH", "600002.SH", "600003.SH"]
    keys = pd.MultiIndex.from_product([dates, symbols], names=["trade_date", "ts_code"])
    market = pd.DataFrame({
        "st": False, "can_sell": True, "can_buy": True, "price_factor": 1.0,
        "amount": 2_000_000, "prev_amount_20": 2_000_000_000.0,
    }, index=keys)
    pool = pd.DataFrame({
        "eligible": True, "amount_20": 1_000_000_000, "l1_code": "801010.SI",
        "l1_name": "农林牧渔", "total_mv": 1_000_000,
        "pe_ttm": [10, 15, 20] * len(dates), "pb": [1, 1.5, 2] * len(dates),
        "amount_ratio": [.8, .9, 1] * len(dates), "return_60_skip5": [.2, .1, .0] * len(dates),
    }, index=keys).reset_index().set_index("trade_date")
    cfg = research.PortfolioTarget(None, .85, 6.0, stagger_cohorts=True)
    _, trades, positions = replay(pool, market, dates, DIRECTIONS[2], None, .002, cfg)
    assert positions.loc[positions.trade_date.eq(dates[1]), "ts_code"].tolist() == [symbols[0]]
    assert set(positions.loc[positions.trade_date.eq(dates[21]), "ts_code"]) == set(symbols[:2])
    fills = trades.loc[trades.trade_date.eq(dates[41])].set_index("ts_code")
    assert fills.sold.loc[symbols[0]] > 0
    assert fills.bought.loc[symbols[2]] > 0
    assert symbols[1] not in fills.index


def test_ttm_profitability_uses_disclosed_same_quarter_comparator():
    symbol = "600001.SH"
    income = pd.DataFrame({
        "ts_code": symbol, "end_date": ["20230331", "20231231", "20240331", "20240331"],
        "known_date": ["20230425", "20240401", "20240425", "20240426"],
        "revenue": [80, 420, 100, 200], "oper_cost": [50, 290, 60, 60],
    })
    assets = pd.DataFrame({
        "ts_code": symbol, "end_date": ["20230331", "20240331"],
        "known_date": ["20230425", "20240425"], "total_assets": [200, 250],
    })
    before = research.profitability_snapshot({"income_vip": income, "balancesheet_vip": assets}, "20240426")
    assert before.gross_profitability.iloc[0] == pytest.approx((40 + 130 - 30) / 250)
    assert before.negative_asset_growth.iloc[0] == pytest.approx(-.25)
    after = research.profitability_snapshot({"income_vip": income, "balancesheet_vip": assets}, "20240429")
    assert after.gross_profitability.iloc[0] == pytest.approx((140 + 130 - 30) / 250)
