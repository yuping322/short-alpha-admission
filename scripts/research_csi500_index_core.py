"""Replay the CSI 500 stock-selection sleeve with a liquid benchmark ETF allocation."""
from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

from research_large_mid_alpha import (
    DIRECTIONS,
    ONE_WAY_COST,
    PortfolioTarget,
    add_industry,
    constituent_history,
    cumulative,
    daily_panel,
    load_sessions,
    metrics,
    replay,
)

INDEX = "000905.SH"
BENCHMARK = "H00905.CSI"
ETF = "510500.SH"
ETF_COLUMN = "etf_net_return"
REFERENCE_PORTFOLIO = PortfolioTarget(ETF, equity_weight=0.75, rolling_turnover_limit=6.0)
WINDOWS = {
    "untouched_2021": ("20210401", "20210831", "20200901", "20210331", "historical_2021.parquet"),
    "undisturbed_history": ("20220301", "20240229", "20210901", "20220228", "historical.parquet"),
    "development": ("20240301", "20261207", "20230901", "20240229", "sse.parquet"),
}


def load_etf(root: Path, sessions: list[str]) -> tuple[pd.DataFrame, pd.Series]:
    bars = pd.read_parquet(root / "fund_daily" / f"{ETF}.parquet").set_index("trade_date", verify_integrity=True)
    factor = pd.read_parquet(root / "fund_adj" / f"{ETF}.parquet").set_index("trade_date", verify_integrity=True)
    bars = bars.join(factor[["adj_factor"]], validate="one_to_one").reindex(sessions)
    if bars[["adj_factor", "close", "high", "low", "vol", "amount"]].isna().any().any():
        raise ValueError("Complete ETF quote and corporate-action inputs are required")
    adjusted = bars.close * bars.adj_factor
    fund_return = adjusted.pct_change(fill_method=None).rename(ETF_COLUMN)
    # Conservative proxy for access to the closing auction when only daily quotes are available.
    can_trade = bars.vol.gt(0) & bars.high.gt(bars.low)
    market = pd.DataFrame({
        "trade_date": bars.index, "ts_code": ETF, "amount": bars.amount,
        "price_factor": 1 + fund_return, "prev_amount_20": bars.amount.rolling(20).median().shift() * 1000,
        "st": False, "can_buy": can_trade, "can_sell": can_trade,
    }).set_index(["trade_date", "ts_code"])
    return market, fund_return


def run(root: Path, events: Path, out: Path, window: str) -> None:
    start, end, warmup, anchor, calendar_file = WINDOWS[window]
    sessions, benchmark = load_sessions(
        root, end, start=start, warmup=warmup, scopes=(INDEX,), calendar_file=calendar_file,
    )
    members = constituent_history(root, events, sessions, start=start, anchor=anchor, scopes=(INDEX,))
    market = daily_panel(root, set(members.ts_code), sessions)
    panel = members.merge(market.reset_index(), on=["trade_date", "ts_code"], how="left", validate="one_to_one")
    pool = add_industry(root, panel).set_index("trade_date")
    etf_market, etf_return = load_etf(root, sessions)
    market = pd.concat([market, etf_market]).sort_index()
    evaluation_days = list(benchmark.index)
    etf_returns = etf_return.loc[evaluation_days].copy()
    # Run from cash on the strategy's first executable session and apply the same cost.
    first_fill_day = evaluation_days[1]
    if not etf_market.loc[(first_fill_day, ETF), "can_buy"]:
        raise ValueError("Buy-and-hold ETF comparator cannot trade on the first allocation date")
    etf_returns.loc[evaluation_days[:2]] = 0
    out.mkdir(parents=True, exist_ok=True)
    summaries = []
    for fee in (ONE_WAY_COST, 2 * ONE_WAY_COST):
        etf_single = etf_returns.copy()
        etf_single.loc[first_fill_day] = 1 / (1 + fee) - 1
        daily, trades, holdings = replay(
            pool, market, evaluation_days, DIRECTIONS[2], None, fee, REFERENCE_PORTFOLIO,
        )
        daily[ETF_COLUMN] = etf_single
        daily = daily.join(benchmark)
        daily["turnover_252d"] = ((daily.buy_turnover + daily.sell_turnover) / 2).rolling(252, min_periods=1).sum()
        exposure = holdings.loc[holdings.ts_code.eq(ETF)].set_index("trade_date").weight
        daily["etf_weight"] = exposure.reindex(daily.index, fill_value=0)
        daily["stock_weight"] = 1 - daily.cash_weight - daily.etf_weight
        gross_by_day = trades.assign(gross=trades.bought + trades.sold)
        stock_gross = gross_by_day.loc[gross_by_day.ts_code.ne(ETF)].groupby("trade_date").gross.sum()
        mark = daily.nav + fee * gross_by_day.groupby("trade_date").gross.sum().reindex(daily.index, fill_value=0)
        stock_turnover = stock_gross.reindex(daily.index, fill_value=0).div(mark).mean() * 126
        overall = metrics(daily, benchmark, BENCHMARK)
        etf_excess = overall["total_return"] - cumulative(etf_single)
        limits = daily.turnover_252d.max()
        summaries.append({
            "window": window, "fee_bp": int(round(fee * 10000)), **overall,
            "max_rolling_252_turnover": limits, "own_etf_excess_pp": etf_excess,
            "etf_total_return": cumulative(etf_single), "stock_weight": daily.stock_weight.mean(),
            "etf_weight": daily.etf_weight.mean(), "stock_turnover_whole_sleeve": stock_turnover,
            "stock_turnover_on_average_stock_weight": stock_turnover / daily.stock_weight.mean(),
            "passes": min(overall["own_excess_pp"], overall["csi1000_excess_pp"], etf_excess) > 0
            and limits <= REFERENCE_PORTFOLIO.rolling_turnover_limit + 1e-9,
        })
        label = f"{window}_{int(round(fee * 10000))}bp"
        daily.to_csv(out / f"{label}_daily.csv")
        trades.to_parquet(out / f"{label}_trades.parquet", index=False)
        holdings.to_parquet(out / f"{label}_holdings.parquet", index=False)
    pd.DataFrame(summaries).to_csv(out / f"{window}_metrics.csv", index=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--events", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--window", choices=WINDOWS, required=True)
    args = parser.parse_args()
    run(args.data, args.events, args.output, args.window)
