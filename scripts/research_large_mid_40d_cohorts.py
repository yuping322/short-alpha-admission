"""Compare two staggered 40-session stock sleeves on the two historical index pools."""
from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

from research_csi500_index_core import WINDOWS
from research_large_mid_alpha import (
    ONE_WAY_COST,
    POOLS,
    REVIEW_SESSIONS,
    PortfolioTarget,
    add_industry,
    constituent_history,
    daily_panel,
    financial_vintages,
    load_sessions,
    metrics,
    profitability_snapshot,
    replay,
)
from research_large_mid_stock_only import holding_days

FIELDS = {"income_vip": ("revenue", "oper_cost"), "balancesheet_vip": ("total_assets",)}
SCORES = ("sw1_pv_value", "sw1_profitability_investment")
POLICY = PortfolioTarget(None, .85, 6.0, stagger_cohorts=True)




def audit_phases(pool: pd.DataFrame, market: pd.DataFrame, benchmark: pd.DataFrame) -> pd.DataFrame:
    """Stress the fixed CSI 500 candidate's review calendar without choosing an offset."""
    offsets = (0, 5, 10, 15)
    common_start = max(offsets) + REVIEW_SESSIONS + 1
    sessions = benchmark.index.to_list()
    rows = []
    for fee in (ONE_WAY_COST, 2 * ONE_WAY_COST):
        for offset in offsets:
            daily, _, _ = replay(
                pool, market, sessions, "sw1_pv_value", None, fee, POLICY,
                entry_model="next_open", review_offset=offset,
            )
            common = daily.iloc[common_start:]
            results = metrics(common, benchmark.loc[common.index], "H00905.CSI")
            rolling = ((daily.buy_turnover + daily.sell_turnover) / 2).rolling(252, min_periods=1)
            rows.append({
                "fee_bp": round(fee * 10000), "review_offset": offset,
                **results, "rolling_turnover": rolling.sum().max(),
            })
    return pd.DataFrame(rows)


def run(
    root: Path, events: Path, out: Path, window: str, entry_model: str, *, phase_audit: bool = False,
) -> None:
    start, end, warmup, anchor, calendar_file = WINDOWS[window]
    sessions, benchmark = load_sessions(root, end, start=start, warmup=warmup, calendar_file=calendar_file)
    members = constituent_history(root, events, sessions, start=start, anchor=anchor)
    symbols = set(members.ts_code)
    market = daily_panel(root, symbols, sessions)
    panel = members.merge(market.reset_index(), on=["trade_date", "ts_code"], how="left", validate="one_to_one")
    panel = add_industry(root, panel)
    evaluation_days = benchmark.index.to_list()
    out.mkdir(parents=True, exist_ok=True)
    if phase_audit:
        pool = panel.loc[panel.index_code.eq("000905.SH")].set_index("trade_date")
        audit_phases(pool, market, benchmark).to_csv(out / f"{window}_csi500_phase_audit.csv", index=False)
        return
    vintages = financial_vintages(root / "profitability", symbols, FIELDS)
    snapshots = {day: profitability_snapshot(vintages, day) for day in evaluation_days[::REVIEW_SESSIONS]}
    rows = []
    for index_code, (bench_code, _) in POOLS.items():
        pool = panel.loc[panel.index_code.eq(index_code)].set_index("trade_date")
        for score in SCORES:
            funds = snapshots if score == "sw1_profitability_investment" else None
            for fee in (ONE_WAY_COST, 2 * ONE_WAY_COST):
                daily, trades, holdings = replay(
                    pool, market, evaluation_days, score, funds, fee, POLICY, entry_model=entry_model,
                )
                label = f"{window}_{entry_model}_{index_code[:6]}_{score}_{round(fee * 10000)}bp"
                trade_daily = (daily.buy_turnover + daily.sell_turnover) / 2
                daily["turnover_252"] = trade_daily.rolling(252, min_periods=1).sum()
                daily.join(benchmark).to_csv(out / f"{label}_daily.csv")
                trades.to_parquet(out / f"{label}_trades.parquet", index=False)
                holdings.to_parquet(out / f"{label}_holdings.parquet", index=False)
                holding = holding_days(holdings, evaluation_days)
                outcome = metrics(daily, benchmark, bench_code)
                rolling_turnover = daily.turnover_252.max()
                rows.append({
                    "window": window, "entry_model": entry_model, "index": index_code,
                    "score": score, "fee_bp": round(fee * 10000), **outcome,
                    "rolling_turnover": rolling_turnover,
                    "median_completed_hold": holding.median(), "max_completed_hold": holding.max(),
                    "closed_holds_over_40": int(holding.gt(40).sum()), "closed_holds": len(holding),
                    "minimum_scored_names": daily.scored_names.min(),
                    "median_scored_names": daily.scored_names.median(),
                    "passes_returns": min(outcome["own_excess_pp"], outcome["csi1000_excess_pp"]) > 0,
                    "passes_turnover": max(rolling_turnover, outcome["annual_symmetric_turnover"]) <= 6.0 + 1e-8,
                })
    pd.DataFrame(rows).to_csv(out / f"{window}_{entry_model}_metrics.csv", index=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--events", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--window", choices=WINDOWS, required=True)
    parser.add_argument("--entry-model", choices=("next_open", "next_close"), required=True)
    parser.add_argument("--audit-phases", action="store_true", help="Audit the fixed CSI 500 candidate on open quotes")
    args = parser.parse_args()
    run(args.data, args.events, args.output, args.window, args.entry_model, phase_audit=args.audit_phases)
