from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.commands.etf import main
from short_alpha_admission.etf.book_comparison import (
    ADJUSTED_DATA_SCHEMA, BOOK_ID, DEFENSE_CODES, FIXED_WEIGHTS, load_book_ledger, replay_book,
)
from short_alpha_admission.etf.defense import Market, backtest
from short_alpha_admission.etf.sources import UNIVERSE
from short_alpha_admission.infrastructure.files import sha256_file
from short_alpha_admission.paper.evidence import FORWARD_CONTEXT_ARTIFACTS, SESSION_ARTIFACTS


@pytest.fixture
def comparison_inputs() -> tuple[pd.DataFrame, Market, pd.DatetimeIndex]:
    dates = pd.bdate_range("2024-01-01", periods=260)
    t = np.arange(len(dates))
    symbols = list(UNIVERSE)
    close = pd.DataFrame({
        symbol: 100 + t * (.02 + index * .003) + np.sin(t / 3 + index) * .1
        for index, symbol in enumerate(symbols)
    }, index=dates)
    market = Market(close * .999, close, close * 0 + 100_000_000, close * 0, close.iloc[:, :0])
    sessions = dates[-62:]
    equity = pd.Series(10_000_000 * (1 + .0003 * np.sin(t / 9)), index=dates).loc[dates[-63]:]
    prior = equity.shift(fill_value=10_000_000)
    stock = pd.DataFrame({
        "opening_equity_cny": prior, "equity_cny": equity, "cash_cny": 3_000_000.,
        "buy_notional_cny": 300_000., "fees_cny": 450., "net_return": equity / prior - 1,
    })
    return stock, market, sessions


def test_book_replay_uses_equal_stock_holdings_and_costs_at_each_rebalance(comparison_inputs) -> None:
    stock, market, sessions = comparison_inputs
    daily, summary, targets = replay_book(stock, market, sessions, .10)
    assert set(summary["case"]) == {"cash", "fixed", "momentum", "risk_parity"}
    assert set(summary["cost_bps"]) == {10, 20}
    assert len(daily) == len(sessions) * 8
    assert daily.groupby("trade_date")["stock_market_value_cny"].nunique().eq(1).all()
    np.testing.assert_allclose(
        daily["stock_market_value_cny"] + daily["cash_cny"] + daily["etf_market_value_cny"], daily["equity_cny"],
    )
    cash = daily.loc[daily["case"].eq("cash") & daily["cost_bps"].eq(10)]
    np.testing.assert_allclose(cash["net_return"], stock.loc[sessions, "net_return"])
    assert cash["etf_fee_cny"].eq(0).all()
    assert set(targets["security_code"]) <= {*FIXED_WEIGHTS, "511360.SH", "CASH"}
    assert targets["signal_date"].lt(targets["effective_date"]).all()
    assert targets.groupby("case")["effective_date"].min().eq(sessions[0]).all()
    fixed = daily.loc[daily["case"].eq("fixed") & daily["cost_bps"].eq(10)]
    assert fixed["etf_fee_cny"].gt(0).sum() > 1
    by_cost = summary.loc[summary["case"].eq("fixed")].set_index("cost_bps")
    assert by_cost.at[20, "total_return"] < by_cost.at[10, "total_return"]


def test_book_replay_rejects_a_cash_shortfall_or_gap(comparison_inputs) -> None:
    stock, market, sessions = comparison_inputs
    with pytest.raises(ValueError, match="exactly the requested sessions"):
        replay_book(stock.drop(sessions[4]), market, sessions, .10)
    stock.loc[sessions[4], "buy_notional_cny"] = 2_400_000.
    with pytest.raises(ValueError, match="stock funding cannot support"):
        replay_book(stock, market, sessions, .10)


def test_unfilled_sales_cannot_fund_rebalancing_buys() -> None:
    dates = pd.bdate_range("2026-01-01", periods=30)
    gold, bond = "518880.SH", "511010.SH"
    prices = pd.DataFrame({gold: 100., bond: 100.}, index=dates)
    amounts = pd.DataFrame({gold: 100., bond: 100_000.}, index=dates)
    amounts.loc[dates[0], gold] = 1_000_000.
    market = Market(prices, prices, amounts, prices, prices)
    targets = pd.DataFrame([
        (dates[20], gold, 1.), (dates[21], bond, 1.),
    ], columns=["effective_date", "security_code", "target_weight"])
    daily = backtest(market, targets, dates[20], dates[21], 10, trade_limit_from_adv=.0002)
    first_nav = 1 / 1.001
    sold, bought = .02, .02 * .999 / 1.001
    assert daily["gross_turnover"].iloc[0] == pytest.approx(first_nav)
    assert daily["gross_turnover"].iloc[1] == pytest.approx((sold + bought) / first_nav)
    assert daily["nav"].iloc[1] == pytest.approx(first_nav - .001 * (sold + bought))
    np.testing.assert_allclose(daily["cash_weight"], 0., atol=1e-12)


def write_session(book: Path, date: pd.Timestamp, fields: dict) -> Path:
    session = book / f"sessions/trade_date={date.date()}"
    session.mkdir(parents=True)
    for name in (*SESSION_ARTIFACTS, *FORWARD_CONTEXT_ARTIFACTS):
        (session / name).write_text("{}")
    file = session / "portfolio_daily_pnl.parquet"
    pd.DataFrame([{"trade_date": date, **fields}]).to_parquet(file)
    (session / "manifest.json").write_text(json.dumps({
        "trade_date": str(date.date()), "status": "COMPLETE", "book_kind": "FORWARD",
        "runtime_config_id": BOOK_ID, "portfolio_release": {"portfolio_release_id": "fixture"},
        "portfolio_approval": {"approval_sha256": "fixture"},
        "artifacts": {path.name: sha256_file(path) for path in session.iterdir()},
    }))
    return file


def test_compare_book_cli_reads_hashed_sessions_and_writes_a_separate_evidence_run(tmp_path, comparison_inputs) -> None:
    stock, market, sessions = comparison_inputs
    book, source, output = (tmp_path / name for name in ["book", "source", "result"])
    for day, row in stock.iterrows():
        write_session(book, day, row.to_dict())
    source.mkdir()
    bars = [{
        "trade_date": day, "ts_code": code, "open_adj": market.opens.at[day, code],
        "close_adj": market.closes.at[day, code], "amount_cny": market.amount.at[day, code],
    } for day in market.closes.index for code in DEFENSE_CODES]
    pd.DataFrame(bars).to_parquet(source / "adjusted_bars.parquet", index=False)
    pd.DataFrame({"trade_date": market.closes.index}).to_parquet(source / "trade_calendar.parquet", index=False)
    (source / "manifest.json").write_text(json.dumps({
        "schema_version": ADJUSTED_DATA_SCHEMA,
        "sha256": {file.name: sha256_file(file) for file in source.iterdir()},
    }))

    assert main([
        "compare-book", "--book", str(book), "--source", str(source),
        "--start", str(sessions[0].date()), "--end", str(sessions[-1].date()), "--output", str(output),
    ]) == 0
    manifest = json.loads((output / "manifest.json").read_text())
    assert manifest["state"] == "RESEARCH_ONLY"
    assert len(manifest["stock_session_manifest_sha256"]) == len(sessions) + 1
    assert len(pd.read_parquet(output / "daily.parquet")) == 8 * len(sessions)
    corrupt = book / f"sessions/trade_date={sessions[-1].date()}/portfolio_daily_pnl.parquet"
    corrupt.write_text("corrupted")
    with pytest.raises(ValueError, match="artifact_hash_mismatch"):
        load_book_ledger(book, stock.index)
    with pytest.raises(ValueError, match="ETF calendar omits"):
        load_book_ledger(book, stock.index.delete(2))
