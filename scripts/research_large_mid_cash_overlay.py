"""Compare funded research sleeves against an ETF and the existing SAA cash allocation."""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from research_large_mid_alpha import cumulative, drawdown

SLEEVE_WEIGHT = 0.10


def daily_returns(path: Path, value_column: str) -> pd.Series:
    if path.suffix == ".parquet":
        rows = pd.read_parquet(path, columns=["trade_date", value_column])
    else:
        rows = pd.read_csv(path, usecols=["trade_date", value_column])
    dates = pd.to_datetime(rows.trade_date.astype(str), format="mixed").dt.normalize()
    returns = rows.set_index(dates, verify_integrity=True)[value_column].sort_index()
    if returns.empty or returns.index.hasnans or not np.isfinite(returns).all() or returns.le(-1).any():
        raise ValueError(f"Invalid daily returns in {path}")
    return returns


def run(incumbent: Path, etf: Path, candidates: dict[str, Path], output: Path) -> None:
    base = daily_returns(incumbent, "net_return")
    sleeves = {"csi500_etf": daily_returns(etf, "etf_net_return")}
    sleeves.update({name: daily_returns(path, "net_return") for name, path in candidates.items()})
    for name, returns in sleeves.items():
        if not returns.index.equals(base.index):
            raise ValueError(f"Overlay {name} must exactly match incumbent trading dates")

    base_nav = (1 + base).cumprod()
    nav = pd.DataFrame({"incumbent_cash": base_nav})
    for name, returns in sleeves.items():
        nav[name] = base_nav + SLEEVE_WEIGHT * ((1 + returns).cumprod() - 1)
    daily = nav.pct_change(fill_method=None)
    daily.iloc[0] = nav.iloc[0] - 1

    rows = []
    periods = {"full": daily, **{str(year): group for year, group in daily.groupby(daily.index.year)}}
    for period, frame in periods.items():
        base_return = cumulative(frame.incumbent_cash)
        etf_return = cumulative(frame.csi500_etf)
        for name, returns in frame.items():
            total = cumulative(returns)
            std = returns.std(ddof=1)
            rows.append({
                "period": period, "case": name, "sessions": len(returns), "total_return": total,
                "max_drawdown": drawdown(returns).min(),
                "sharpe_rf0": np.sqrt(252) * returns.mean() / std if std > 0 else np.nan,
                "increment_vs_cash": total - base_return, "increment_vs_etf": total - etf_return,
            })
    output.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(output / "metrics.csv", index=False)
    nav.to_csv(output / "nav.csv", index_label="trade_date")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--incumbent", required=True, type=Path)
    parser.add_argument("--etf", required=True, type=Path, help="Daily CSI500 ETF comparator at the same fee")
    parser.add_argument("--candidate", action="append", nargs=2, required=True, metavar=("LABEL", "CSV"))
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    candidates = {name: Path(file) for name, file in args.candidate}
    if len(candidates) != len(args.candidate) or {"incumbent_cash", "csi500_etf"} & candidates.keys():
        parser.error("Candidate labels must be distinct and cannot shadow the reference series")
    run(args.incumbent, args.etf, candidates, args.output)
