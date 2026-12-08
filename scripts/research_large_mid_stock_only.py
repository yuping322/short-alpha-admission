"""Run the frozen stock-only comparisons across both PIT index pools."""
from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

from research_csi500_index_core import WINDOWS
from research_large_mid_alpha import (
    ONE_WAY_COST,
    POOLS,
    PortfolioTarget,
    add_industry,
    constituent_history,
    daily_panel,
    load_sessions,
    metrics,
    replay,
)

SCORES = ("sw1_pv_value", "sw1_value_lowvol")
POLICIES = {
    "cash_buffer_40d": PortfolioTarget(None, equity_weight=.80, rolling_turnover_limit=6.0),
    "rank_retention_60d": PortfolioTarget(None, equity_weight=1.0, rolling_turnover_limit=6.0, max_hold_sessions=60),
}


def holding_days(positions: pd.DataFrame, sessions: list[str]) -> pd.Series:
    """Count completed holding runs by actual session, including execution delays."""
    dates = {day: i for i, day in enumerate(sessions)}
    rows = positions[["trade_date", "ts_code"]].assign(session=lambda x: x.trade_date.map(dates))
    rows = rows.sort_values(["ts_code", "session"])
    breaks = rows.groupby("ts_code").session.diff().ne(1)
    runs = breaks.groupby(rows.ts_code).cumsum()
    age = rows.groupby(["ts_code", runs]).session.agg(["size", "max"])
    return age.loc[age["max"].lt(len(sessions) - 1), "size"]


def audit_csi300_phases(pool: pd.DataFrame, market: pd.DataFrame, benchmark: pd.DataFrame) -> pd.DataFrame:
    """Run four preselected weekly offsets with a common measurement start."""
    sessions = benchmark.index.to_list()
    policy = POLICIES["rank_retention_60d"]
    rows = []
    for fee in (ONE_WAY_COST, 2 * ONE_WAY_COST):
        for offset in (0, 5, 10, 15):
            daily, _, _ = replay(
                pool, market, sessions, "sw1_pv_value", None, fee, policy,
                entry_model="next_open", review_offset=offset,
            )
            # The most delayed allocation takes place on session index 16.
            common = daily.iloc[16:]
            result = metrics(common, benchmark.loc[common.index], "H00300.CSI")
            rolling = ((daily.buy_turnover + daily.sell_turnover) / 2).rolling(252, min_periods=1)
            rows.append({
                "fee_bp": int(round(fee * 10000)), "review_offset": offset,
                **result, "rolling_turnover": rolling.sum().max(),
            })
    return pd.DataFrame(rows)


def run(
    root: Path, events: Path, out: Path, window: str, entry_model: str, phase_audit: bool = False,
) -> None:
    start, end, warmup, anchor, calendar_file = WINDOWS[window]
    sessions, benchmark = load_sessions(root, end, start=start, warmup=warmup, calendar_file=calendar_file)
    members = constituent_history(root, events, sessions, start=start, anchor=anchor)
    market = daily_panel(root, set(members.ts_code), sessions)
    panel = members.merge(market.reset_index(), on=["trade_date", "ts_code"], how="left", validate="one_to_one")
    panel = add_industry(root, panel)
    evaluation_days = benchmark.index.to_list()
    out.mkdir(parents=True, exist_ok=True)
    if phase_audit:
        pool = panel.loc[panel.index_code.eq("000300.SH")].set_index("trade_date")
        audit_csi300_phases(pool, market, benchmark).to_csv(out / f"csi300_60d_phase_{window}.csv", index=False)
        return
    rows = []
    for index_code, (benchmark_code, _) in POOLS.items():
        pool = panel.loc[panel.index_code.eq(index_code)].set_index("trade_date")
        for score_name in SCORES:
            for policy_name, policy in POLICIES.items():
                for fee in (ONE_WAY_COST, 2 * ONE_WAY_COST):
                    daily, trades, holdings = replay(
                        pool, market, evaluation_days, score_name, None, fee, policy, entry_model=entry_model,
                    )
                    price = int(round(10000 * fee))
                    name = f"{window}_{index_code[:6]}_{score_name}_{policy_name}_{price}bp"
                    daily["turnover_252"] = ((daily.buy_turnover + daily.sell_turnover) / 2).rolling(
                        252, min_periods=1,
                    ).sum()
                    daily.join(benchmark).to_csv(out / f"{name}_daily.csv")
                    trades.to_parquet(out / f"{name}_trades.parquet", index=False)
                    holdings.to_parquet(out / f"{name}_holdings.parquet", index=False)
                    ages = holding_days(holdings, evaluation_days)
                    outcome = metrics(daily, benchmark, benchmark_code)
                    turnover = daily.turnover_252.max()
                    rows.append({
                        "window": window,
                        "entry_model": entry_model,
                        "index": index_code,
                        "score": score_name,
                        "policy": policy_name,
                        "fee_bp": price,
                        **outcome,
                        "rolling_turnover": turnover,
                        "median_completed_hold": ages.median(),
                        "max_completed_hold": ages.max(),
                        "closed_holds_over_40": int(ages.gt(40).sum()),
                        "closed_holds": len(ages),
                        "passes_returns": min(outcome["own_excess_pp"], outcome["csi1000_excess_pp"]) > 0,
                        "passes_turnover": max(turnover, outcome["annual_symmetric_turnover"]) <= 6.0 + 1e-8,
                    })
    pd.DataFrame(rows).to_csv(out / f"{window}_metrics.csv", index=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--events", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--window", choices=WINDOWS, required=True)
    parser.add_argument("--entry-model", choices=("next_close", "next_open"), default="next_close")
    parser.add_argument("--audit-csi300-phases", action="store_true", help="Check the fixed 60-day CSI 300 candidate's open fills")
    args = parser.parse_args()
    run(args.data, args.events, args.output, args.window, args.entry_model, args.audit_csi300_phases)
