"""Replay the same small-cap signals with and without the consistency overlay."""

from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

from short_alpha_admission.contracts.signals import validate_signals
from short_alpha_admission.execution.accounting import daily_pnl
from short_alpha_admission.execution.simulator import ExecutionConfig, apply_execution
from short_alpha_admission.review.core import metrics
from short_alpha_admission_extensions.research.micro_cap_consistency import consistency_gate, gate_executions


def replay(
    signals: pd.DataFrame, prices: pd.DataFrame, gate: pd.DataFrame,
    sessions: pd.DatetimeIndex, cost: float,
) -> dict[str, pd.DataFrame]:
    if signals.empty:
        raise ValueError("no baseline signals in the replay window")
    validate_signals(signals)
    if len(signals[["strategy_id", "strategy_version"]].drop_duplicates()) != 1:
        raise ValueError("provide one frozen strategy version on the baseline board")
    if not signals["side"].eq("long").all() or not signals["signal_date"].isin(sessions).all():
        raise ValueError("baseline signals must be long and on the replay calendar")
    if not gate["available"].reindex(sessions).eq(True).all():
        raise ValueError("incomplete consistency gate coverage in replay window")

    calendar = pd.Series(sessions)
    config = ExecutionConfig(
        entry_model="next_vwap", min_amount_cny=20_000_000, block_b_share=True,
        block_star_board=True, one_way_cost=cost, slippage_mode="none",
    )
    executions = apply_execution(signals, prices, config, calendar=calendar)
    if not (executions["can_enter"] & executions["filled_weight"].gt(0)).any():
        raise ValueError("no baseline fills in the replay window")
    # Keep raw quotes for order sizing and limits. Mark economic returns on the
    # vendor's ex-rights reference when the raw close jumps on a corporate action.
    accounting_prices = prices.sort_values(["stock_code", "trade_date"]).copy()
    traded = accounting_prices["volume"].gt(0)
    if not accounting_prices.loc[traded, "pre_close"].gt(0).all():
        raise ValueError("positive ex-rights reference price required for every traded bar")
    change = accounting_prices["close"].div(accounting_prices["pre_close"]).where(traded, 1.0)
    accounting_prices["close_adjusted"] = change.groupby(accounting_prices["stock_code"]).cumprod()
    adjustment = accounting_prices["close_adjusted"].div(accounting_prices["close"])
    lookup = accounting_prices.assign(adjustment=adjustment).set_index(["stock_code", "trade_date"])["adjustment"]
    entry_keys = pd.MultiIndex.from_frame(executions[["stock_code", "entry_date"]])
    executions["entry_price"] *= lookup.reindex(entry_keys).to_numpy()
    accounting_prices["close"] = accounting_prices.pop("close_adjusted")
    accounting_prices["up_limit"] *= adjustment
    accounting_prices["down_limit"] *= adjustment

    result = {}
    for name, orders in {
        "baseline": executions, "consistency": gate_executions(executions, gate["clear"], sessions),
    }.items():
        daily, _ = daily_pnl(orders, accounting_prices, calendar=calendar, netted_rebalance=True)
        columns = ["net_return", "turnover", "capital_usage"]
        if daily.empty:
            result[name] = pd.DataFrame(0., index=sessions, columns=columns)
        else:
            result[name] = daily.set_index("trade_date")[columns].reindex(sessions, fill_value=0.)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--signals", required=True, type=Path, help="Frozen SAA signal board parquet")
    parser.add_argument("--prices", required=True, type=Path, help="SAA raw quote/limit panel parquet")
    parser.add_argument("--universe", required=True, type=Path, help="PIT overlay universe parquet")
    parser.add_argument("--benchmark", required=True, type=Path, help="trade_date/close parquet with 240-session warmup")
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    signals = pd.read_parquet(args.signals)
    prices = pd.read_parquet(args.prices)
    universe = pd.read_parquet(args.universe)
    benchmark = pd.read_parquet(args.benchmark, columns=["trade_date", "close"])
    for frame, column in [(signals, "signal_date"), (prices, "trade_date"),
                          (universe, "trade_date"), (benchmark, "trade_date")]:
        frame[column] = pd.to_datetime(frame[column]).dt.normalize()
    benchmark = benchmark.set_index("trade_date")["close"].sort_index()
    sessions = benchmark.loc[args.start:args.end].index
    if sessions.empty:
        parser.error("benchmark has no sessions within the requested window")
    signals = signals.loc[signals["signal_date"].isin(sessions)]
    gate = consistency_gate(universe.loc[universe["trade_date"].le(sessions[-1])], benchmark)
    prices = prices.loc[prices["trade_date"].le(sessions[-1]) & prices["stock_code"].isin(signals["stock_code"])]
    args.output.mkdir(parents=True, exist_ok=False)

    summary_rows, all_daily = [], []
    for bps in (15, 30):
        for name, daily in replay(signals, prices, gate, sessions, bps / 10000).items():
            all_daily.append(daily.assign(cost_bps=bps, case=name))
            periods = {"full": daily, **{str(year): rows for year, rows in daily.groupby(daily.index.year)}}
            for period, frame in periods.items():
                # Include starting cash at NAV 1 when measuring period drawdown.
                returns = metrics(pd.concat([pd.Series([0.]), frame["net_return"]], ignore_index=True))
                summary_rows.append({
                    "period": period, "case": name, "cost_bps": bps, "sessions": len(frame),
                    "total_return": returns["total_return"],
                    "max_drawdown": returns["max_drawdown"],
                    "one_way_turnover": frame["turnover"].sum(),
                    "mean_capital_usage": frame["capital_usage"].mean(),
                })
    pd.DataFrame(summary_rows).to_csv(args.output / "metrics.csv", index=False)
    pd.concat(all_daily).to_csv(args.output / "daily.csv", index_label="trade_date")
    gate.loc[sessions].to_csv(args.output / "gate.csv")


if __name__ == "__main__":
    main()
