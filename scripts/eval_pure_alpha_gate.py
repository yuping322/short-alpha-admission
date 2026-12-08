"""Score one candidate daily-return file on the four pure-alpha gates."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from short_alpha_admission.research.pure_alpha_gate import GateSeries, evaluate_gate


def _indexed(path: Path | None) -> pd.DataFrame | None:
    if path is None:
        return None
    frame = pd.read_csv(path)
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    return frame.set_index("trade_date")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--returns", type=Path, required=True)
    parser.add_argument("--strategy-id", required=True)
    parser.add_argument("--asset-class", choices=("etf", "stock", "cb"), required=True)
    parser.add_argument("--style", choices=("resident", "sniper"), required=True)
    parser.add_argument("--accounting", required=True)
    parser.add_argument("--cost-bps", type=int, required=True)
    parser.add_argument("--stress-bps", type=int, required=True)
    parser.add_argument("--stress-returns", type=Path)
    parser.add_argument("--engines", type=Path)
    parser.add_argument("--benchmarks", type=Path)
    parser.add_argument("--factors", type=Path)
    parser.add_argument("--trades", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    returns = _indexed(args.returns)
    stress = _indexed(args.stress_returns) if args.stress_returns else returns
    engines = _indexed(args.engines)
    benchmarks = _indexed(args.benchmarks)
    factors = _indexed(args.factors)
    trades = None
    if args.trades:
        trades = pd.read_csv(args.trades)["pnl"]
    if engines is not None and "net_return" in engines.columns and engines.shape[1] == 2:
        engines = engines[["net_return"]]
    verdict = evaluate_gate(GateSeries(
        strategy_id=args.strategy_id,
        asset_class=args.asset_class,
        style=args.style,
        accounting=args.accounting,
        cost_bps=args.cost_bps,
        stress_cost_bps=args.stress_bps,
        net_return=returns["net_return"],
        stress_return=stress["net_return"],
        gross_turnover=returns["gross_turnover"],
        trade_pnl=trades,
        engines=None if engines is None else engines.drop(columns=["net_return", "gross_turnover"], errors="ignore"),
        benchmarks=None if benchmarks is None else benchmarks.drop(columns=["net_return", "gross_turnover"], errors="ignore"),
        factors=None if factors is None else factors.drop(columns=["net_return", "gross_turnover"], errors="ignore"),
    ))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(verdict, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps({"strategy_id": args.strategy_id, "verdict": verdict["verdict"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
