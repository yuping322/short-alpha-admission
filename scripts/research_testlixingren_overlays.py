"""Run the testlixingren market filters or paired intraday entry replay."""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from replay_minute_execution import SLOTS, execution, read_sessions
from short_alpha_admission.data import normalize_stock_code
from short_alpha_admission_extensions.research.testlixingren_overlays import (
    ENTRY_PROFILES, entry_scores, market_overlays,
)


def replay_entry(orders: pd.DataFrame, bars_dir: Path, limits: Path, profile: str,
                 mode: str, threshold: float) -> pd.DataFrame:
    orders = orders[["stock_code", "trade_date", "shares"]].copy()
    orders["stock_code"] = orders.stock_code.map(normalize_stock_code)
    orders["trade_date"] = pd.to_datetime(orders.trade_date, errors="raise").dt.normalize()
    qty = pd.to_numeric(orders.shares, errors="raise")
    if (orders.empty or orders.trade_date.isna().any() or orders.stock_code.eq("").any()
            or orders.duplicated(["stock_code", "trade_date"]).any()
            or not (np.isfinite(qty) & qty.gt(0) & qty.mod(100).eq(0)).all()):
        raise ValueError("supply one buy mother order per stock/day, in positive multiples of 100 shares")
    orders["shares"] = qty.astype(int)
    codes = sorted(orders.stock_code.unique())
    sessions, _ = read_sessions(bars_dir, codes, limits)
    rows = []
    for code, group in orders.groupby("stock_code"):
        missing = [(code, day) for day in group.trade_date if (code, day) not in sessions]
        if missing:
            raise ValueError(f"missing eligible minute/price-band session for {missing[0]}")
        bars = pd.read_parquet(bars_dir / f"{code}.parquet").sort_values("bar_end")
        eligible = bars.bar_end.dt.normalize().isin([day for sym, day in sessions if sym == code])
        bars = bars.loc[eligible].copy()
        bars["score"] = entry_scores(bars, profile)
        by_date = bars.groupby(bars.bar_end.dt.normalize())
        for order in group.itertuples(index=False):
            day = order.trade_date
            vwap, volume, close, arrival, band = sessions[(code, day)]
            scores = by_date.get_group(day).score.to_numpy()
            deadline = int(SLOTS.get_loc("14:30"))
            matches = np.flatnonzero(scores[:deadline] >= threshold)
            slot = int(matches[0]) + 1 if len(matches) else (deadline if mode == "timing_only" else len(SLOTS))
            for case, slip, impact in (("base", 3, 35), ("stress", 8, 70)):
                common = (vwap, volume, arrival, close[-1], day, order.shares, "buy",
                          100, band, np.array([]), "urgent", slip, impact)
                baseline = execution(*common)
                overlay = execution(*common, start_slot=slot)
                rows.append({
                    "stock_code": code, "trade_date": day, "shares": order.shares, "scenario": case,
                    "trigger_bar_end": SLOTS[slot - 1] if len(matches) else None,
                    "first_eligible_bar_end": SLOTS[slot] if slot < len(SLOTS) else None,
                    "baseline_fill_rate": baseline["fill_rate"], "overlay_fill_rate": overlay["fill_rate"],
                    "baseline_is_bps": baseline["is_bps"], "overlay_is_bps": overlay["is_bps"],
                    "overlay_savings_bps": baseline["is_bps"] - overlay["is_bps"],
                })
    return pd.DataFrame(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    market = commands.add_parser("market")
    market.add_argument("--index", type=Path, required=True, help="CSV with trade_date, high, low, pe_ratio")
    market.add_argument("--pmi", type=Path, help="CSV with actual pub_date and pmi")
    market.add_argument("--out", type=Path, required=True)
    entry = commands.add_parser("entry")
    entry.add_argument("--orders", type=Path, required=True, help="buy orders CSV with trade_date, stock_code, shares")
    entry.add_argument("--bars", type=Path, required=True)
    entry.add_argument("--limits", type=Path, required=True)
    entry.add_argument("--out", type=Path, required=True)
    entry.add_argument("--profile", choices=ENTRY_PROFILES, default="general")
    entry.add_argument("--mode", choices=("timing_only", "rank_filter"), default="timing_only")
    entry.add_argument("--threshold", type=float, default=.58)
    args = parser.parse_args()
    if args.command == "market":
        result = market_overlays(pd.read_csv(args.index), pd.read_csv(args.pmi) if args.pmi else None)
    else:
        if not 0 <= args.threshold <= 1:
            parser.error("--threshold must be in [0, 1]")
        result = replay_entry(pd.read_csv(args.orders), args.bars, args.limits,
                              args.profile, args.mode, args.threshold)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    result.to_csv(args.out, index=False)


if __name__ == "__main__":
    main()
