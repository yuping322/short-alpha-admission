#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

PROJECT = Path(__file__).resolve().parent
ROOT = PROJECT
SRC = PROJECT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from short_alpha_admission.accounting import daily_pnl
from short_alpha_admission.data import amount_to_cny, limit_panel, normalize_vwap_price, static_st_flags, stock_panel
from short_alpha_admission.execution import ExecutionConfig, apply_execution
from short_alpha_admission.regime import activation_plan, market_snapshot
from short_alpha_admission.review import metrics, pnl_correlation, strategy_board
from short_alpha_admission.schema import validate_signals
from short_alpha_admission.strategies import build_industry_heat, build_industry_heat_regime
from short_alpha_admission.strategies.industry_heat import STRATEGY_VERSION as FOCUSED_VERSION
from short_alpha_admission.strategies.industry_heat_regime import STRATEGY_VERSION as REGIME_VERSION
from short_alpha_admission.paths import canonical_output_root


# The legacy-focused entry point remains available for Industry Heat regression;
# generic multi-strategy execution is resolved through registry.py.
VARIANTS = {
    "focused_d3_v2": {
        "builder": build_industry_heat,
        "version": FOCUSED_VERSION,
        "top_industries": 5,
        "top_names": 30,
        "turnover_quantile": 0.5,
        "signal_min_amount_cny": 0.0,
        "alpha_mode": "limit_up",
        "defect_tags": "capacity_small;industry_concentrated;static_industry_map",
        "known_limits": ["static industry map", "static ST fallback", "no approved benchmark"],
    },
    "tradable_diffusion_v1": {
        "builder": build_industry_heat_regime,
        "version": REGIME_VERSION,
        "top_industries": 5,
        "top_names": 10,
        "turnover_quantile": 0.7,
        "signal_min_amount_cny": 20_000_000.0,
        "alpha_mode": "nonlimit_low_turn_pcr_window",
        "defect_tags": "capacity_small;industry_concentrated;static_st_fallback;pcr_dependency;sparse_window",
        "known_limits": ["static ST fallback", "option PCR source timing", "no approved benchmark"],
    },
}
PERIODS = {
    "research": (pd.Timestamp("2021-01-01"), pd.Timestamp("2023-12-31")),
    "validation": (pd.Timestamp("2024-01-01"), pd.Timestamp("2024-12-31")),
    "lockbox": (pd.Timestamp("2025-01-01"), pd.Timestamp("2026-12-31")),
}


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git_sha() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    except Exception:
        return "unknown"


def period_label(values: pd.Series) -> pd.Series:
    dates = pd.to_datetime(values)
    result = pd.Series("out_of_sample", index=dates.index, dtype="object")
    for label, (start, end) in PERIODS.items():
        result.loc[dates.between(start, end)] = label
    return result


def write_migration_diff(signals: pd.DataFrame, out: Path) -> None:
    """Compare legacy and migrated picks at both stock/date and date-summary levels."""
    legacy_path = canonical_output_root(PROJECT) / "runs" / "legacy_baseline_20260712" / "signal_board.parquet"
    legacy_csv_path = canonical_output_root(PROJECT) / "legacy" / "d1d3_alpha_poc" / "focused_stock_signals.csv"
    if not legacy_path.exists() and not legacy_csv_path.exists():
        pd.DataFrame(columns=["signal_date", "stock_code", "legacy_present", "v2_present", "match_status"]).to_csv(
            out / "migration_diff.csv", index=False
        )
        return
    if legacy_path.exists():
        legacy = pd.read_parquet(legacy_path, columns=["trade_date", "stock_code", "strategy_id", "rank_pct"])
        legacy = legacy[legacy["strategy_id"].eq("industry_heat")].rename(columns={"rank_pct": "legacy_rank"})
    else:
        legacy = pd.read_csv(legacy_csv_path, usecols=["trade_date", "stock_code", "rank"])
        legacy = legacy.rename(columns={"rank": "legacy_rank"})
    legacy["signal_date"] = pd.to_datetime(legacy["trade_date"])
    legacy = legacy[["signal_date", "stock_code", "legacy_rank"]].drop_duplicates(
        ["signal_date", "stock_code"]
    )
    current = signals[["signal_date", "stock_code", "rank_pct"]].rename(columns={"rank_pct": "v2_rank_pct"}).drop_duplicates(
        ["signal_date", "stock_code"]
    )
    row_diff = legacy.merge(current, on=["signal_date", "stock_code"], how="outer", indicator=True)
    row_diff["legacy_present"] = row_diff["_merge"].ne("right_only")
    row_diff["v2_present"] = row_diff["_merge"].ne("left_only")
    row_diff["match_status"] = row_diff["_merge"].map(
        {"both": "BOTH", "left_only": "LEGACY_ONLY", "right_only": "V2_ONLY"}
    )
    row_diff = row_diff.drop(columns="_merge").sort_values(["signal_date", "match_status", "stock_code"])
    dates = sorted(set(legacy.signal_date) | set(current.signal_date))
    rows = []
    for date in dates:
        old = set(legacy.loc[legacy.signal_date.eq(date), "stock_code"])
        new = set(current.loc[current.signal_date.eq(date), "stock_code"])
        union = old | new
        rows.append(
            {
                "signal_date": date,
                "legacy_names": len(old),
                "v2_names": len(new),
                "intersection": len(old & new),
                "union": len(union),
                "jaccard": len(old & new) / len(union) if union else 1.0,
                "legacy_only": len(old - new),
                "v2_only": len(new - old),
            }
        )
    daily_diff = pd.DataFrame(rows)
    daily_diff["period_label"] = period_label(daily_diff["signal_date"])
    row_diff = row_diff.merge(daily_diff[["signal_date", "jaccard"]], on="signal_date", how="left", validate="many_to_one")
    row_diff.to_csv(out / "migration_diff.csv", index=False)
    daily_diff.to_csv(out / "migration_diff_daily.csv", index=False)
    summary = {
        "legacy_signal_source": str((legacy_path if legacy_path.exists() else legacy_csv_path).relative_to(ROOT)),
        "new_signal_source": f"raw_{str(signals['strategy_version'].iloc[0])}",
        "legacy_rows": int(len(legacy)),
        "v2_rows": int(len(current)),
        "overlap_dates": int((daily_diff.legacy_names.gt(0) & daily_diff.v2_names.gt(0)).sum()),
        "mean_jaccard": float(daily_diff.jaccard.mean()) if not daily_diff.empty else None,
        "row_diff_counts": {str(k): int(v) for k, v in row_diff.match_status.value_counts().items()},
        "note": "lineage diff between legacy focused signals and the raw-data Industry Heat candidate; parity is a separate acceptance question.",
    }
    (out / "migration_diff_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")


def admission_decision(period_board: pd.DataFrame) -> tuple[str, str]:
    """Apply the fixed first-pass gate to already computed period metrics."""
    by_period = period_board.set_index("period_label")
    validation = by_period.loc["validation"] if "validation" in by_period.index else None
    lockbox = by_period.loc["lockbox"] if "lockbox" in by_period.index else None
    if validation is None or lockbox is None:
        return "DataBlocked", "research/validation/lockbox periods are incomplete"
    if float(validation["mean"]) <= 0 or float(lockbox["mean"]) <= 0:
        return "Reject", "costed daily PnL is not positive in both validation and lockbox"
    if float(lockbox["sharpe"]) <= 0.6 or float(lockbox["max_drawdown"]) <= -0.20:
        return "Watch", "returns pass the direction check but fail the first-pass risk gate"
    return "Promote", "fixed performance gate passed; verify data-quality hard blocks before activation"


def enrich_prices(signals: pd.DataFrame, start: str, end: str | None) -> pd.DataFrame:
    prices = stock_panel(ROOT, signals.stock_code.unique(), start, end)
    if prices.empty:
        raise RuntimeError("no price data for generated signals")
    limits = limit_panel(ROOT, signals.stock_code.unique())
    if limits.empty:
        raise RuntimeError("stk_limit data is required for migrated execution")
    prices = prices.merge(
        limits[["stock_code", "trade_date", "up_limit", "down_limit"]],
        on=["stock_code", "trade_date"],
        how="left",
        validate="one_to_one",
    )
    prices = prices.merge(
        static_st_flags(ROOT, signals.stock_code.unique()), on="stock_code", how="left", validate="many_to_one"
    )
    prices["amount_cny"] = amount_to_cny(prices)
    prices["vwap"] = normalize_vwap_price(prices)
    if prices.duplicated(["stock_code", "trade_date"]).any():
        raise ValueError("enriched price panel lost its primary key")
    return prices


def execution_sensitivity(signals: pd.DataFrame, prices: pd.DataFrame, args: argparse.Namespace, version: str) -> pd.DataFrame:
    rows = []
    for entry in ("next_open", "next_vwap"):
        for cost in (0.0, 0.001, 0.0015, 0.003):
            executions = apply_execution(signals, prices, ExecutionConfig(
                one_way_cost=cost, capital_base_cny=args.capital_base_cny,
                min_amount_cny=args.min_amount_cny, max_open_gap=args.max_open_gap,
                participation_rate=args.participation_rate, entry_model=entry,
            ))
            daily, _ = daily_pnl(executions, prices, cost=cost)
            if daily.empty:
                continue
            for label, group in daily.assign(period_label=period_label(daily.trade_date)).groupby("period_label"):
                rows.append(
                    {
                        "strategy_id": "industry_heat",
                        "strategy_version": version,
                        "entry_model": entry,
                        "one_way_cost": cost,
                        "period_label": label,
                        "fill_ratio": float(executions.fill_ratio.mean()),
                        "tradable_signal_rate": float(executions.can_enter.mean()),
                        "max_capital_usage": float(group.capital_usage.max()),
                        **metrics(group.net_return),
                    }
                )
    return pd.DataFrame(rows)


def legacy_execution_isolation(prices: pd.DataFrame, args: argparse.Namespace) -> pd.DataFrame:
    """Run frozen legacy Industry Heat picks through the new execution ledger."""
    path = canonical_output_root(PROJECT) / "runs" / "legacy_baseline_20260712" / "signal_board.parquet"
    if not path.exists():
        return pd.DataFrame()
    legacy = pd.read_parquet(path)
    legacy = legacy[legacy["strategy_id"].eq("industry_heat")].copy()
    legacy = legacy.rename(columns={"trade_date": "signal_date"})
    legacy["strategy_version"] = "legacy_baseline_strict"
    legacy["entry_model"] = "next_vwap"
    legacy = legacy[["strategy_id", "strategy_version", "signal_date", "stock_code", "target_weight", "hold_days", "entry_model"]]
    legacy_prices = enrich_prices(legacy, args.start, args.end)
    executions = apply_execution(legacy, legacy_prices, ExecutionConfig(
        one_way_cost=args.cost, capital_base_cny=args.capital_base_cny,
        min_amount_cny=args.min_amount_cny, max_open_gap=args.max_open_gap,
        participation_rate=args.participation_rate, entry_model="next_vwap",
    ))
    daily, _ = daily_pnl(executions, legacy_prices, cost=args.cost)
    if daily.empty:
        return pd.DataFrame()
    rows = []
    for label, group in daily.assign(period_label=period_label(daily.trade_date)).groupby("period_label"):
        rows.append({
            "source": "legacy_baseline_20260712",
            "strategy_id": "industry_heat",
            "strategy_version": "legacy_baseline_strict",
            "entry_model": "next_vwap",
            "one_way_cost": args.cost,
            "period_label": label,
            "signal_count": int(len(executions)),
            "tradable_signal_rate": float(executions.can_enter.mean()),
            "fill_ratio": float(executions.fill_ratio.mean()),
            **metrics(group.net_return),
        })
    return pd.DataFrame(rows)


def run(args: argparse.Namespace) -> Path:
    run_id = args.run_id or datetime.now().strftime("%Y%m%d_%H%M%S")
    out = Path(args.output_root).expanduser() / run_id
    if out.exists():
        raise FileExistsError(f"run directory already exists: {out}")
    out.mkdir(parents=True)
    variant = VARIANTS[args.variant]
    version = variant["version"]
    builder = variant["builder"]
    signals, observations = builder(
        ROOT, args.start, args.end, args.pool,
    )
    if signals.empty:
        raise RuntimeError("industry_heat generated no signals")
    validate_signals(signals)
    prices = enrich_prices(signals, args.start, args.end)
    executions = apply_execution(signals, prices, ExecutionConfig(
        one_way_cost=args.cost, capital_base_cny=args.capital_base_cny,
        min_amount_cny=args.min_amount_cny, max_open_gap=args.max_open_gap,
        participation_rate=args.participation_rate, entry_model=args.entry,
    ))
    daily, holdings = daily_pnl(executions, prices, cost=args.cost)
    if daily.empty:
        raise RuntimeError("industry_heat has no fully held tranches after execution")
    daily["period_label"] = period_label(daily["trade_date"])
    daily["net_excess"] = daily["net_return"]  # benchmark is intentionally not yet approved.
    signals.to_parquet(out / "signal_board.parquet", index=False)
    executions.to_parquet(out / "execution_board.parquet", index=False)
    holdings.to_parquet(out / "holdings.parquet", index=False)
    daily.to_parquet(out / "daily_strategy_pnl.parquet", index=False)
    observations.to_parquet(out / "signal_observations.parquet", index=False)
    legacy_execution_isolation(prices, args).to_csv(out / "legacy_execution_isolation.csv", index=False)
    strategy_board(daily).to_csv(out / "single_strategy_board.csv", index=False)
    daily.assign(year=pd.to_datetime(daily.trade_date).dt.year).groupby(
        ["strategy_id", "strategy_version", "year"]
    ).net_return.apply(lambda s: pd.Series(metrics(s))).unstack().reset_index().to_csv(out / "yearly_board.csv", index=False)
    period_rows = []
    for label, group in daily.groupby("period_label"):
        period_rows.append({"strategy_id": "industry_heat", "strategy_version": version, "period_label": label, **metrics(group.net_return)})
    period_board = pd.DataFrame(period_rows)
    period_board.to_csv(out / "period_board.csv", index=False)
    execution_sensitivity(signals, prices, args, version).to_csv(out / "execution_sensitivity.csv", index=False)
    pnl_correlation(daily).to_csv(out / "pnl_correlation_matrix.csv")
    write_migration_diff(signals, out)
    decision_name, decision_reason = admission_decision(period_board)
    decision = pd.DataFrame([{
        "strategy_id": "industry_heat",
        "strategy_version": version,
        "decision": decision_name,
        "admission_role": "Window",
        "enabled": False,
        "reason": decision_reason,
        "source_quality": "import_validated",
        "defect_tags": variant["defect_tags"],
    }])
    decision.to_csv(out / "decision_table.csv", index=False)
    memo_lines = [
        f"# Industry Heat {version} admission memo",
        "",
        f"Decision: **{decision_name}**",
        f"Reason: {decision_reason}",
        "",
        "The result uses T+1 execution, rolling D3 accounting, finite participation, and one-way cost sensitivity.",
        "Legacy signals are comparison evidence only; they are not used as runtime inputs.",
        "",
        f"Known data limitations: {', '.join(variant['known_limits'])}.",
    ]
    (out / "decision_memo.md").write_text("\n".join(memo_lines) + "\n", encoding="utf-8")
    snapshot = market_snapshot(prices, args.end)
    (out / "regime_snapshot.json").write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
    activation_plan(snapshot, decision).to_csv(out / "activation_plan.csv", index=False)
    manifest = {
        "run_id": run_id,
        "created_at": datetime.now().isoformat(),
        "git_sha": git_sha(),
        "strategies": ["industry_heat"],
        "start": args.start,
        "end": args.end,
        "pool": args.pool,
        "top_industries": variant["top_industries"],
        "top_names": variant["top_names"],
        "entry": args.entry,
        "one_way_cost": args.cost,
        "capital_base_cny": args.capital_base_cny,
        "min_amount_cny": args.min_amount_cny,
        "participation_rate": args.participation_rate,
        "turnover_quantile": variant["turnover_quantile"],
        "market_ret_5d_min": None,
        "turnover_source": "daily_turnover_rate_f",
        "limit_expansion_min": 0.0,
        "limit_expansion_max": None,
        "signal_min_amount_cny": variant["signal_min_amount_cny"],
        "alpha_mode": variant["alpha_mode"],
        "strategy_version": version,
        "source_quality": "import_validated",
        "known_limits": variant["known_limits"],
        "artifacts": {p.name: file_hash(p) for p in out.iterdir() if p.is_file()},
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the migrated Industry Heat admission candidate")
    parser.add_argument("--start", default="2021-01-01")
    parser.add_argument("--end", default="2026-06-30")
    parser.add_argument("--pool", default="csi1000")
    parser.add_argument("--entry", choices=["next_open", "next_vwap"], default="next_vwap")
    parser.add_argument("--cost", type=float, default=0.0015)
    parser.add_argument("--capital-base-cny", type=float, default=10_000_000.0)
    parser.add_argument("--min-amount-cny", type=float, default=20_000_000.0)
    parser.add_argument("--max-open-gap", type=float, default=0.07)
    parser.add_argument("--participation-rate", type=float, default=0.02)
    parser.add_argument("--variant", choices=sorted(VARIANTS), default="focused_d3_v2")
    parser.add_argument("--strategies", help="comma-separated registered strategy ids; uses the generic runner")
    parser.add_argument("--weights", help="comma-separated strategy_id=weight pairs for generic runner")
    parser.add_argument("--run-id")
    parser.add_argument("--output-root", default=str(canonical_output_root(PROJECT) / "runs"))
    args = parser.parse_args()
    if args.strategies:
        from short_alpha_admission.runner import run_registered

        run_registered(
            root=ROOT, project_root=PROJECT,
            strategy_ids=[item.strip() for item in args.strategies.split(",") if item.strip()],
            start=args.start, end=args.end, output_root=Path(args.output_root),
            run_id=args.run_id or datetime.now().strftime("%Y%m%d_%H%M%S"), weights_text=args.weights,
            cost=args.cost, capital_base_cny=args.capital_base_cny,
            min_amount_cny=args.min_amount_cny, max_open_gap=args.max_open_gap,
            participation_rate=args.participation_rate,
        )
        return 0
    return 0 if run(args) else 1


if __name__ == "__main__":
    raise SystemExit(main())
