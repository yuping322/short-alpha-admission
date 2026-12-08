"""Historically replay a first-release, seasonally adjusted gross-profit signal."""
from __future__ import annotations

import argparse
from bisect import bisect_right
from pathlib import Path

import numpy as np
import pandas as pd

from research_csi500_index_core import WINDOWS
from research_large_mid_40d_cohorts import FIELDS
from research_large_mid_alpha import (
    EXCLUDED_FINANCIAL,
    ONE_WAY_COST,
    POOLS,
    EventAllocations,
    PortfolioTarget,
    add_industry,
    constituent_history,
    cumulative,
    daily_panel,
    financial_vintages,
    load_sessions,
    metrics,
    replay,
)
from research_large_mid_stock_only import holding_days

POSITION_WEIGHT = .02
PORTFOLIO = PortfolioTarget(None, equity_weight=.85, rolling_turnover_limit=6.0)
MAX_INDUSTRY = .15


def report_history(frame: pd.DataFrame, fields: list[str]) -> dict:
    periods = pd.PeriodIndex(pd.to_datetime(frame.end_date, format="%Y%m%d"), freq="Q")
    values = frame.assign(quarter=periods)
    return {
        key: list(group[["known_date", *fields]].itertuples(index=False, name=None))
        for key, group in values.sort_values("known_date").groupby(["ts_code", "quarter"], sort=True)
    }


def last_as_announced(records: list[tuple], available: str) -> tuple[float, ...] | None:
    for row in reversed(records):
        if row[0] <= available:
            return row[1:]
    return None


def first_reports(vintages: dict[str, pd.DataFrame], sessions: list[str]) -> pd.DataFrame:
    """Calculate each original release using only comparator filings then available."""
    income = report_history(vintages["income_vip"], ["revenue", "oper_cost"])
    assets = report_history(vintages["balancesheet_vip"], ["total_assets"])

    def ytd(symbol: str, quarter: pd.Period, date: str) -> float:
        value = last_as_announced(income.get((symbol, quarter), []), date)
        return (value[0] - value[1]) if value is not None else np.nan

    def previous_ytd(symbol: str, quarter: pd.Period, date: str) -> float:
        return 0.0 if quarter.quarter == 1 else ytd(symbol, quarter - 1, date)

    rows = []
    for (symbol, quarter), records in income.items():
        available, revenue, cost = records[0]
        position = bisect_right(sessions, available)
        if position == 0 or position == len(sessions):
            continue
        gross = revenue - cost - previous_ytd(symbol, quarter, available)
        prior = ytd(symbol, quarter - 4, available) - previous_ytd(symbol, quarter - 4, available)
        if not np.isfinite(gross) or not np.isfinite(prior):
            continue
        before_assets = np.nan
        for lag in (1, 2):
            value = last_as_announced(assets.get((symbol, quarter - lag), []), available)
            if value is not None and np.isfinite(value[0]) and value[0] > 0:
                before_assets = value[0]
                break
        if np.isfinite(before_assets):
            rows.append((sessions[position], symbol, available, str(quarter), gross, (gross - prior) / before_assets))
    return pd.DataFrame(rows, columns=[
        "trade_date", "ts_code", "announced_date", "report_quarter", "gross_profit", "gross_improvement",
    ])


def select_events(
    members: pd.DataFrame, releases: pd.DataFrame, benchmark: pd.Series, confirm: bool,
) -> pd.DataFrame:
    people = members.merge(releases, on=["trade_date", "ts_code"], how="inner", validate="one_to_many")
    good = (
        people.eligible.eq(True) & people.amount_20.ge(20_000_000) & people.l1_code.notna()
        & ~people.l1_code.isin(EXCLUDED_FINANCIAL) & people.gross_profit.gt(0)
        & people.gross_improvement.gt(0)
    )
    selected = people.loc[good].copy()
    selected["reaction_excess"] = selected.price_factor - 1 - selected.trade_date.map(benchmark)
    if confirm:
        selected = selected.loc[selected.reaction_excess.gt(0)]
    order = selected.sort_values(["trade_date", "gross_improvement", "ts_code"], ascending=[True, False, True])
    return order.drop_duplicates(["trade_date", "ts_code"], keep="first")


def run(root: Path, events: Path, out: Path, window: str, delayed: bool) -> None:
    start, end, warmup, anchor, calendar_file = WINDOWS[window]
    sessions, benchmark = load_sessions(root, end, start=start, warmup=warmup, calendar_file=calendar_file)
    membership = constituent_history(root, events, sessions, start=start, anchor=anchor)
    symbols = set(membership.ts_code)
    market = daily_panel(root, symbols, sessions)
    panel = membership.merge(market.reset_index(), on=["trade_date", "ts_code"], how="left", validate="one_to_one")
    panel = add_industry(root, panel)
    vintage = financial_vintages(root / "profitability", symbols, FIELDS)
    releases = first_reports(vintage, sessions)
    evaluation_days = benchmark.index.to_list()
    shift = pd.Series(evaluation_days[1:], index=evaluation_days[:-1])
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for index, (own, _) in POOLS.items():
        members = panel.loc[panel.index_code.eq(index)]
        pool = members.set_index("trade_date")
        for confirmed in (False, True):
            label = "price_confirmed" if confirmed else "fundamental_only"
            chosen = select_events(members, releases, benchmark[own], confirmed)
            if delayed:
                chosen = chosen.assign(trade_date=chosen.trade_date.map(shift)).dropna(subset=["trade_date"])
            orders = {day: dict.fromkeys(group.ts_code, POSITION_WEIGHT) for day, group in chosen.groupby("trade_date")}
            allocations = EventAllocations(orders, MAX_INDUSTRY)
            chosen.to_csv(out / f"{window}_{index[:6]}_{label}_signals.csv", index=False)
            for fee in (ONE_WAY_COST, 2 * ONE_WAY_COST):
                daily, trades, positions = replay(
                    pool, market, evaluation_days, label, None, fee, PORTFOLIO,
                    entry_model="next_open", event_allocations=allocations,
                )
                outcome = metrics(daily, benchmark, own)
                turnover = (daily.buy_turnover + daily.sell_turnover) / 2
                peak_turnover = turnover.rolling(252, min_periods=1).sum().max()
                ages = holding_days(positions, evaluation_days)
                matched = daily.cash_weight.rsub(1).shift().fillna(0) * benchmark[own]
                daily["exposure_matched_index_return"] = matched
                daily["turnover_252"] = turnover.rolling(252, min_periods=1).sum()
                name = f"{window}_{index[:6]}_{label}_{round(fee * 10000)}bp"
                daily.join(benchmark).to_csv(out / f"{name}_daily.csv")
                trades.to_parquet(out / f"{name}_trades.parquet", index=False)
                positions.to_parquet(out / f"{name}_holdings.parquet", index=False)
                rows.append({
                    "window": window, "index": index, "mode": label, "extra_lag": delayed,
                    "fee_bp": round(fee * 10000), **outcome,
                    "published_positive_events": len(chosen), "buy_fills": int(trades.bought.gt(0).sum()),
                    "rolling_turnover": peak_turnover,
                    "median_completed_hold": ages.median(), "closed_holds_over_40": int(ages.gt(40).sum()),
                    "max_completed_hold": ages.max(),
                    "matched_own_excess_pp": outcome["total_return"] - cumulative(matched),
                    "passes_returns": min(outcome["own_excess_pp"], outcome["csi1000_excess_pp"]) > 0,
                    "passes_turnover": max(peak_turnover, outcome["annual_symmetric_turnover"]) <= 6.0 + 1e-8,
                })
    pd.DataFrame(rows).to_csv(out / f"{window}_metrics.csv", index=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--events", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--window", choices=WINDOWS, required=True)
    parser.add_argument("--extra-lag", action="store_true", help="Stress execution with one more session of delay")
    args = parser.parse_args()
    run(args.data, args.events, args.output, args.window, args.extra_lag)
