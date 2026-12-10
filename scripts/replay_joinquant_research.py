#!/usr/bin/env python3
"""Run fixed-exposure JoinQuant comparisons through SAA's netted paper account."""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path

import pandas as pd

from short_alpha_admission.config.runtime import PortfolioRiskConfig
from short_alpha_admission.contracts.signals import validate_signals
from short_alpha_admission.execution.simulator import ExecutionConfig
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.paper.account import POSITION_COLUMNS, plan_account, settle_account
from short_alpha_admission.plugins.registry import resolve_registry
from short_alpha_admission_extensions.data_sources.local_tushare import LocalTushareProvider
from short_alpha_admission_extensions.strategies.joinquant_research import BREADTH_ID, HOLD, TURNOVER_ID

BREADTH_BASE = "industry_reversal_v1"
BREADTH_MA20 = "industry_breadth_rotation_v1"
TURNOVER_BASE = "csi500_ind_pv_val_20d_v1"
PLAIN_MOMENTUM = "csi500_plain_20d_momentum_control"
STRATEGIES = (BREADTH_BASE, BREADTH_ID, TURNOVER_BASE, TURNOVER_ID, BREADTH_MA20)
KEY = ["stock_code", "trade_date"]
EQUITY_TARGET = 0.70
REPLACEMENT = EQUITY_TARGET * 0.05
CAPITAL = 10_000_000.0
COST_BPS = (20, 25)


class ResearchProvider(LocalTushareProvider):
    """Use a date-stamped status panel where a strict external source is supplied."""

    def __init__(self, root: Path, status: Path | None, excluded_codes: set[str], industry_covered_only: bool):
        super().__init__(root)
        self.excluded_codes = excluded_codes
        self.industry_covered_only = industry_covered_only
        self.status = None
        if status is not None:
            flags = pd.read_parquet(status, columns=KEY + ["is_st_pit", "is_suspended"])
            flags["trade_date"] = pd.to_datetime(flags.trade_date)
            if flags.isna().any().any() or flags.duplicated(KEY).any():
                raise ValueError("historical trading status has missing or duplicate rows")
            if not all(pd.api.types.is_bool_dtype(flags[c]) for c in ("is_st_pit", "is_suspended")):
                raise ValueError("historical ST and suspension status must be explicit booleans")
            self.status = flags

    def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
        if self.status is None or dataset_id != "st_flags_pit":
            frame = super().read(dataset_id, request)
            if dataset_id == "stock_daily" and self.excluded_codes:
                frame = frame.loc[~frame.stock_code.isin(self.excluded_codes)]
            if dataset_id == "stock_daily" and self.industry_covered_only and not frame.empty:
                labels = super().read("industry_pit", request)
                observed = labels.loc[labels.industry_l2.notna() & labels.industry_l2.ne(""), KEY]
                frame = frame.merge(observed, on=KEY, validate="one_to_one")
            return frame
        flags = self.status.loc[self.status.trade_date.between(request.start, request.end)]
        if request.stock_codes:
            flags = flags.loc[flags.stock_code.isin(request.stock_codes)]
        return flags.copy()


def _price_book(
    provider: ResearchProvider, signals: pd.DataFrame, start: str, end: str,
) -> pd.DataFrame:
    request = DataRequest.build(start, end, sorted(signals.stock_code.unique()))
    quotes = provider.read("stock_daily", request)
    limits = provider.read("stk_limit", request)
    status = provider.read("st_flags_pit", request)
    quotes = quotes.drop(columns="pre_close", errors="ignore").merge(
        limits[KEY + ["up_limit", "down_limit", "pre_close"]], on=KEY, how="left", validate="one_to_one",
    ).merge(status, on=KEY, how="left", validate="one_to_one")
    if quotes.is_st_pit.isna().any():
        raise ValueError("execution prices lack verified ST status for some stock-sessions")
    if "is_suspended" in quotes:
        if quotes.is_suspended.isna().any():
            raise ValueError("execution prices lack verified suspension status for some stock-sessions")
        quotes.loc[quotes.is_suspended, "volume_shares"] = 0
    price_gap = quotes[["up_limit", "down_limit", "pre_close"]].isna().any(axis=1)
    quotes.loc[price_gap, "volume_shares"] = 0
    return quotes.rename(columns={"is_st_pit": "is_st_static"}).assign(volume=lambda x: x.volume_shares)


def _target_sleeves(
    date: pd.Timestamp, equity: float, intents: pd.DataFrame, budgets: dict[str, float],
) -> pd.DataFrame:
    targets = intents.loc[intents.strategy_id.isin(budgets)].copy()
    totals = targets.groupby("strategy_id").target_weight.transform("sum")
    seen = set(targets.strategy_id)
    if seen != set(budgets) or totals.le(0).any():
        raise ValueError(f"incomplete positive target weights on {date.date()} for {sorted(set(budgets) - seen)}")
    targets["feasible_portfolio_weight"] = targets.target_weight.div(totals) * targets.strategy_id.map(budgets)
    targets["feasible_weight"] = targets.feasible_portfolio_weight
    targets["capital_base_cny"] = equity
    targets["tranche_id"] = targets.strategy_id + ":" + date.strftime("%Y-%m-%d")
    targets["hold_days"] = HOLD + 2
    return targets


def _run_case(
    prices: pd.DataFrame,
    sessions: pd.DatetimeIndex,
    intents: dict[pd.Timestamp, pd.DataFrame],
    budgets: dict[str, float],
    config: ExecutionConfig,
    risk: PortfolioRiskConfig,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    capital = cash = config.capital_base_cny
    holdings = pd.DataFrame(columns=POSITION_COLUMNS)
    calendar = pd.DataFrame({"trade_date": sessions})
    price_days = {d: p for d, p in prices.groupby("trade_date", sort=False)}
    empty_prices = prices.iloc[:0]
    empty_targets = next(iter(intents.values())).iloc[:0].copy()
    pnl, fills, positions = [], [], []
    for index, today in enumerate(sessions):
        quotes = price_days.get(today, empty_prices)
        snapshot = {"cash_cny": cash, "equity_cny": capital, "net_return": 0.0,
                    "fees_cny": 0.0, "one_way_turnover": 0.0}
        if index:
            previous = sessions[index - 1]
            targets = empty_targets
            if previous in intents:
                holdings["exit_due"] = True
                targets = _target_sleeves(previous, capital, intents[previous], budgets)
            orders = pd.DataFrame()
            if not targets.empty or holdings.exit_due.eq(True).any():
                reference = price_days.get(previous, empty_prices).set_index("stock_code").close.to_dict()
                # Suspended lots keep their last known mark while their exits are retried.
                reference = {**dict(zip(holdings.stock_code, holdings.mark_price)), **reference}
                orders = plan_account(
                    targets, holdings, reference, equity=capital, signal_date=str(previous.date()), entry_date=today,
                    block_b_share=True, block_star_board=False,
                )
            execution_prices = quotes
            if not orders.empty and orders.action.isin(["BUY", "SELL"]).any():
                history = sessions[max(index - 21, 0):index + 1]
                execution_prices = pd.concat([price_days.get(day, empty_prices) for day in history])
            holdings, _, orders_filled, snapshot = settle_account(
                orders, targets, holdings, execution_prices, calendar, config, date=str(today.date()), cash=cash,
                risk=risk,
            )
            cash, capital = snapshot["cash_cny"], snapshot["equity_cny"]
            if not orders_filled.empty:
                fills.append(orders_filled.assign(trade_date=today))
            if not holdings.empty:
                holdings["portfolio_weight"] = holdings.filled_notional / capital
                positions.append(holdings.assign(trade_date=today))
        pnl.append({"trade_date": today, **snapshot, "equity_weight": 1 - cash / capital})
    return (
        pd.DataFrame(pnl),
        pd.concat(fills, ignore_index=True) if fills else pd.DataFrame(),
        pd.concat(positions, ignore_index=True) if positions else pd.DataFrame(),
    )


def _metrics(daily: pd.DataFrame) -> dict[str, float]:
    nav = (1 + daily.net_return).cumprod()
    return {
        "net_return": float(nav.iloc[-1] - 1),
        "max_drawdown": float(nav.div(nav.cummax()).sub(1).min()),
        "mean_equity_weight": float(daily.equity_weight.mean()),
        "fees_cny": float(daily.fees_cny.sum()),
        "one_way_turnover": float(daily.one_way_turnover.sum()),
    }


def _settle_case(
    case: tuple[str, dict[str, float]], *, prices: pd.DataFrame, sessions: pd.DatetimeIndex,
    intents: dict[pd.Timestamp, pd.DataFrame], output: Path, cost_bps: int,
) -> dict[str, float | str]:
    name, budgets = case
    config = ExecutionConfig(
        one_way_cost=cost_bps / 10_000, capital_base_cny=CAPITAL, min_amount_cny=20_000_000.0,
        block_b_share=True, slippage_mode="fixed", fixed_slippage_bps=0.0, scenario_id=f"{name}_{cost_bps}bp",
    )
    # With isolated sleeves an industry cap can create a different equity
    # exposure before execution. The portfolio comparisons retain the cap.
    risk = PortfolioRiskConfig(
        max_total_weight=.80, max_single_name_weight=.05,
        max_industry_weight=.25 if name.startswith("portfolio_") else None,
    )
    daily, fills, holdings = _run_case(prices, sessions, intents, budgets, config, risk)
    case_dir = output / str(cost_bps) / name
    case_dir.mkdir(parents=True, exist_ok=True)
    for artifact, frame in (("daily", daily), ("fills", fills), ("holdings", holdings)):
        frame.to_parquet(case_dir / f"{artifact}.parquet", index=False)
    return {"case": name, "cost_bps": cost_bps, "sessions": len(sessions), **_metrics(daily)}


def run(
    root: Path, start: str, end: str, output: Path, status: Path | None, data_root: Path | None = None,
    exclude: Path | None = None, industry_covered_only: bool = False,
) -> None:
    excluded_codes = set(exclude.read_text(encoding="utf-8").split()) if exclude else set()
    provider = ResearchProvider(data_root or root, status, excluded_codes, industry_covered_only)
    opening = provider.read("trade_calendar", DataRequest.build(start, end))
    sessions = pd.DatetimeIndex(opening.loc[opening.is_open.astype(int).eq(1), "trade_date"]).unique().sort_values()
    if len(sessions) < 61:
        raise ValueError("comparison needs at least 61 verified out-of-sample sessions")
    specs = resolve_registry(root, list(STRATEGIES))
    all_signals = []
    output.mkdir(parents=True, exist_ok=True)
    builds = [(spec.strategy_id, spec, {}) for spec in specs]
    turnover_spec = next(spec for spec in specs if spec.strategy_id == TURNOVER_ID)
    builds.append((PLAIN_MOMENTUM, turnover_spec, {"plain_momentum_control": True}))
    for case_id, spec, parameters in builds:
        signals, notes = spec.builder(root, start, end, data_provider=provider, **parameters)
        if signals.empty:
            raise ValueError(f"{case_id} produced no signals")
        signals["strategy_id"] = case_id
        validate_signals(signals)
        if not notes.empty:
            notes.to_parquet(output / f"{case_id}_observations.parquet", index=False)
        print(case_id, len(signals), signals.signal_date.nunique(), flush=True)
        all_signals.append(signals)
    signals = pd.concat(all_signals, ignore_index=True)
    signals["industry"] = signals.industry_l2.fillna(signals.industry_tag).fillna("UNCLASSIFIED")
    decisions = sessions[:-1:HOLD]
    intents = dict(tuple(signals.loc[signals.signal_date.isin(decisions)].groupby("signal_date", sort=False)))
    if set(intents) != set(decisions):
        raise ValueError("a predeclared rebalance session is missing signals")
    prices = _price_book(provider, signals, start, end)
    signals.to_parquet(output / "signal_board.parquet", index=False)
    baseline = {BREADTH_BASE: EQUITY_TARGET / 2, TURNOVER_BASE: EQUITY_TARGET / 2}
    cases = {
        **{strategy: {strategy: EQUITY_TARGET} for strategy in (*STRATEGIES, PLAIN_MOMENTUM)},
        "portfolio_base": baseline,
        "portfolio_net_high": {**baseline, BREADTH_BASE: baseline[BREADTH_BASE] - REPLACEMENT, BREADTH_ID: REPLACEMENT},
        "portfolio_turnover": {**baseline, TURNOVER_BASE: baseline[TURNOVER_BASE] - REPLACEMENT, TURNOVER_ID: REPLACEMENT},
    }
    with ProcessPoolExecutor(max_workers=4) as pool:
        for cost_bps in COST_BPS:
            settle = partial(_settle_case, prices=prices, sessions=sessions, intents=intents, output=output,
                             cost_bps=cost_bps)
            rows = []
            for row in pool.map(settle, cases.items()):
                rows.append(row)
                print(row, flush=True)
            pd.DataFrame(rows).to_csv(output / f"summary_{cost_bps}bp.csv", index=False)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--data-root", type=Path, help="Isolated local market data snapshot")
    parser.add_argument("--start", default="2026-01-05")
    parser.add_argument("--end", default="2026-07-10")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--historical-status", type=Path, help="Verified dated ST and suspension flags as Parquet")
    parser.add_argument("--exclude-codes", type=Path, help="Explicit common exclusions, one stock code per line")
    parser.add_argument("--industry-covered-only", action="store_true", help="Restrict all arms to dated industry coverage")
    args = parser.parse_args()
    run(args.root, args.start, args.end, args.output, args.historical_status, args.data_root, args.exclude_codes,
        args.industry_covered_only)


if __name__ == "__main__":
    main()
