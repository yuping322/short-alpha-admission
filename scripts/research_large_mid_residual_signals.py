"""Test residual momentum and reversal as independently frozen stock-selection inputs."""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from research_csi500_index_core import WINDOWS
from research_large_mid_40d_cohorts import POLICY
from research_large_mid_alpha import (
    CODE_CHANGE,
    ONE_WAY_COST,
    POOLS,
    RESIDUAL_MODES,
    REVIEW_SESSIONS,
    add_industry,
    constituent_history,
    daily_panel,
    load_benchmark_returns,
    load_sessions,
    metrics,
    replay,
)
from research_large_mid_stock_only import holding_days

YEAR = 252
MONTH = 21
MIN_ESTIMATION = 208
MIN_RECENT = 19


def historical_stock_returns(root: Path, symbols: set[str], sessions: list[str]) -> pd.DataFrame:
    old, current, effective = CODE_CHANGE
    shards = []
    for day in sessions:
        data = pd.read_parquet(
            root / "daily" / f"{day}.parquet", columns=["ts_code", "trade_date", "close", "pre_close"],
        )
        if not data.trade_date.eq(day).all():
            raise ValueError(f"Incorrect session in raw quotes for {day}")
        if day < effective and current in symbols:
            data = data.loc[~data.ts_code.eq(current)].copy()
            data["ts_code"] = data.ts_code.replace(old, current)
        data = data.loc[data.ts_code.isin(symbols)].copy()
        data["return"] = data.close / data.pre_close.where(data.pre_close.gt(0)) - 1
        shards.append(data[["trade_date", "ts_code", "return"]])
    return pd.concat(shards).pivot(index="trade_date", columns="ts_code", values="return").reindex(sessions)


def residual_scores(market: pd.DataFrame, stock: pd.DataFrame) -> pd.DataFrame:
    """Estimate expected and recent unexpected returns on non-overlapping samples."""
    if len(stock) != YEAR or not stock.index.equals(market.index):
        raise ValueError("Score needs 252 aligned trading sessions")
    x = np.column_stack([np.ones(YEAR), market.to_numpy()])
    y = stock.to_numpy()
    training = y[:-MONTH]
    test = y[-MONTH:]
    rows = []
    for j, symbol in enumerate(stock.columns):
        fit_mask = np.isfinite(training[:, j])
        if fit_mask.sum() < MIN_ESTIMATION:
            continue
        predictors = x[:-MONTH][fit_mask]
        fitting = training[:, j][fit_mask]
        coef, _, rank, _ = np.linalg.lstsq(predictors, fitting, rcond=None)
        if rank < predictors.shape[1]:
            continue
        sigma = np.std(fitting - predictors @ coef, ddof=predictors.shape[1])
        if sigma <= 1e-10:
            continue
        recent = test[:, j] - x[-MONTH:] @ coef
        reverse = -np.nanmean(recent) / sigma if np.isfinite(recent).sum() >= MIN_RECENT else np.nan
        rows.append((symbol, coef[0] / sigma, reverse))
    return pd.DataFrame(rows, columns=["ts_code", "residual_momentum", "residual_reversal"])


def run(root: Path, events: Path, out: Path, window: str, entry_model: str) -> None:
    start, end, warmup, anchor, calendar_file = WINDOWS[window]
    sessions, bench = load_sessions(root, end, start=start, warmup=warmup, calendar_file=calendar_file)
    members = constituent_history(root, events, sessions, start=start, anchor=anchor)
    symbols = set(members.ts_code)
    market = daily_panel(root, symbols, sessions)
    panel = members.merge(market.reset_index(), on=["trade_date", "ts_code"], how="left", validate="one_to_one")
    panel = add_industry(root, panel)

    price_calendar = pd.read_parquet(root / "trade_cal" / "long_price_sse.parquet")
    window_calendar = pd.read_parquet(root / "trade_cal" / calendar_file)
    all_days = sorted({day for day in (*price_calendar.cal_date, *window_calendar.cal_date) if day <= end})
    start_index = all_days.index(bench.index[0])
    if start_index + 1 < YEAR:
        raise ValueError("Price history does not cover the first formation date")
    days = all_days[start_index + 1 - YEAR:]
    histories = historical_stock_returns(root, symbols, days)
    market_history = load_benchmark_returns(root).reindex(days)
    if market_history.isna().any().any():
        raise ValueError("Missing daily benchmark changes during the formation period")
    eval_days = bench.index.to_list()
    snapshots = {}
    for day in eval_days[::REVIEW_SESSIONS]:
        last = days.index(day) + 1
        cut = slice(last - YEAR, last)
        snapshots[day] = residual_scores(market_history.iloc[cut], histories.iloc[cut])

    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for code, (own, _) in POOLS.items():
        pool = panel.loc[panel.index_code.eq(code)].set_index("trade_date")
        for score in RESIDUAL_MODES:
            for fee in (ONE_WAY_COST, 2 * ONE_WAY_COST):
                daily, trades, positions = replay(
                    pool, market, eval_days, score, snapshots, fee, POLICY, entry_model=entry_model,
                )
                turnover = (daily.buy_turnover + daily.sell_turnover) / 2
                daily["turnover_252"] = turnover.rolling(252, min_periods=1).sum()
                name = f"{window}_{entry_model}_{code[:6]}_{score}_{round(fee * 10000)}bp"
                daily.join(bench).to_csv(out / f"{name}_daily.csv")
                trades.to_parquet(out / f"{name}_trades.parquet", index=False)
                positions.to_parquet(out / f"{name}_holdings.parquet", index=False)
                report = metrics(daily, bench, own)
                ages = holding_days(positions, eval_days)
                peak = daily.turnover_252.max()
                rows.append({
                    "window": window, "index": code, "score": score, "entry_model": entry_model,
                    "fee_bp": round(fee * 10000), **report,
                    "max_rolling_turnover": peak, "median_completed_hold": ages.median(),
                    "closed_holds_over_40": int(ages.gt(40).sum()),
                    "minimum_scored_names": daily.scored_names.min(),
                    "passes_returns": min(report["own_excess_pp"], report["csi1000_excess_pp"]) > 0,
                    "passes_turnover": max(report["annual_symmetric_turnover"], peak) <= 6 + 1e-8,
                })
    pd.DataFrame(rows).to_csv(out / f"{window}_{entry_model}_metrics.csv", index=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--window", required=True, choices=WINDOWS)
    parser.add_argument("--entry-model", required=True, choices=("next_open", "next_close"))
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument("--events", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    run(args.data, args.events, args.output, args.window, args.entry_model)
