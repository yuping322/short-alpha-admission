"""Daily replay of the five complement sleeves that cleared the return screen.

Reads an existing local Tushare release. Does not download and does not
change live weights. Each sleeve enters and exits at the next session VWAP.
A later rebalance replaces the book on its entry date. Cost is 15bp on the
one-way turnover of the weight that changes, which is half the L1 distance
times 15bp on each side. Marks between trades use the close. Prices are
unadjusted. Limit-up locks, suspensions, lot size and participation are not
applied.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission_extensions.data_sources.local_tushare import LocalTushareProvider
from short_alpha_admission_extensions.strategies.jq_more import (
    build_csi300_cash_earnings_yield,
    build_csi300_low_beta,
    build_csi300_low_skew,
    build_csi300_rel_reversal_60d,
    build_industry_relative_pb,
)

ONE_WAY = 0.0015
SLEEVES = (
    ("csi300_cash_earnings_yield_v1", build_csi300_cash_earnings_yield),
    ("csi300_low_skew_v1", build_csi300_low_skew),
    ("csi300_industry_relative_reversal_60d_v1", build_csi300_rel_reversal_60d),
    ("industry_relative_pb_v1", build_industry_relative_pb),
    ("csi300_low_beta_v1", build_csi300_low_beta),
)


def _schedules(signals: pd.DataFrame, calendar: list[pd.Timestamp], hold: int) -> list[tuple[pd.Timestamp, pd.Timestamp, dict[str, float]]]:
    position = {day: index for index, day in enumerate(calendar)}
    picks = []
    for signal_date, group in signals.groupby("signal_date", sort=True):
        weights = group.drop_duplicates("stock_code").set_index("stock_code")["target_weight"]
        weights = weights[weights.gt(0)]
        if weights.empty:
            continue
        picks.append((pd.Timestamp(signal_date), {code: float(value) for code, value in weights.items()}))
    books = []
    for ordinal, (signal, weights) in enumerate(picks):
        index = position.get(signal)
        if index is None or index + 1 >= len(calendar):
            continue
        entry = calendar[index + 1]
        natural = calendar[min(index + hold, len(calendar) - 1)]
        exit_date = natural
        if ordinal + 1 < len(picks):
            nxt = position.get(picks[ordinal + 1][0])
            if nxt is not None and nxt + 1 < len(calendar):
                nxt_entry = calendar[nxt + 1]
                if entry < nxt_entry <= natural:
                    exit_date = nxt_entry
        if exit_date <= entry:
            continue
        scale = sum(weights.values())
        books.append((entry, exit_date, {code: weight / scale for code, weight in weights.items()}))
    return books


def _day_return(weights: dict[str, float], left: pd.Series, right: pd.Series) -> float:
    codes = [code for code in weights if code in left.index and code in right.index]
    if not codes:
        return 0.0
    start = left.reindex(codes)
    finish = right.reindex(codes)
    good = start.gt(0) & np.isfinite(start) & np.isfinite(finish)
    if int(good.sum()) == 0:
        return 0.0
    use = [code for code in codes if bool(good[code])]
    raw = np.array([weights[code] for code in use], dtype=float)
    raw = raw / raw.sum()
    return float(np.dot(raw, finish.loc[use].to_numpy() / start.loc[use].to_numpy() - 1.0))


def _l1(old: dict[str, float], new: dict[str, float]) -> float:
    codes = set(old) | set(new)
    return float(sum(abs(new.get(code, 0.0) - old.get(code, 0.0)) for code in codes))


def _held_at_close(books: list[tuple[pd.Timestamp, pd.Timestamp, dict[str, float]]], day: pd.Timestamp) -> dict[str, float]:
    for entry, exit_date, weights in books:
        if entry <= day < exit_date:
            return weights
    return {}


def replay(books: list[tuple[pd.Timestamp, pd.Timestamp, dict[str, float]]], close: pd.DataFrame, vwap: pd.DataFrame, calendar: list[pd.Timestamp]) -> pd.DataFrame:
    rows = []
    for index, day in enumerate(calendar):
        if index == 0:
            continue
        previous = calendar[index - 1]
        before = _held_at_close(books, previous)
        after = _held_at_close(books, day)
        if before != after:
            to_trade = _day_return(before, close.loc[previous], vwap.loc[day]) if before else 0.0
            after_trade = _day_return(after, vwap.loc[day], close.loc[day]) if after else 0.0
            turnover = _l1(before, after) / 2.0
            net = (1.0 + to_trade) * (1.0 + after_trade) - 1.0 - turnover * 2.0 * ONE_WAY
        else:
            net = _day_return(after, close.loc[previous], close.loc[day]) if after else 0.0
            turnover = 0.0
        rows.append({"trade_date": day, "net": net, "turnover": turnover})
    return pd.DataFrame(rows)


def _metrics(frame: pd.DataFrame) -> dict[str, object]:
    wealth = (1.0 + frame["net"]).cumprod()
    total = float(wealth.iloc[-1] - 1.0)
    years = max((frame["trade_date"].iloc[-1] - frame["trade_date"].iloc[0]).days, 1) / 365.25
    by_year = {}
    for year, group in frame.groupby(frame["trade_date"].dt.year):
        by_year[str(int(year))] = float((1.0 + group["net"]).prod() - 1.0)
    return {
        "sessions": int(len(frame)),
        "net": total,
        "annualized": float(wealth.iloc[-1] ** (1.0 / years) - 1.0) if wealth.iloc[-1] > 0 else None,
        "max_drawdown": float(wealth.div(wealth.cummax()).sub(1.0).min()),
        "positive_days": float((frame["net"] > 0).mean()),
        "one_way_turnover": float(frame["turnover"].sum()),
        "by_year": by_year,
    }


def _benchmark(close: pd.DataFrame, weights: pd.DataFrame, calendar: list[pd.Timestamp]) -> pd.DataFrame:
    snaps = sorted(pd.to_datetime(weights["snapshot_date"].unique()))
    grouped = {
        pd.Timestamp(snap): group.drop_duplicates("stock_code").set_index("stock_code")["weight"]
        for snap, group in weights.groupby("snapshot_date")
    }
    rows = []
    current = None
    book: dict[str, float] = {}
    for index, day in enumerate(calendar):
        if index == 0:
            continue
        known = [snap for snap in snaps if snap <= calendar[index - 1]]
        snap = known[-1] if known else snaps[0]
        if snap != current:
            raw = grouped[pd.Timestamp(snap)]
            raw = raw[raw.gt(0)]
            book = {code: float(value) for code, value in raw.items()}
            current = snap
        rows.append({
            "trade_date": day,
            "net": _day_return(book, close.loc[calendar[index - 1]], close.loc[day]),
            "turnover": 0.0,
        })
    return pd.DataFrame(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("/tmp/tushare-jq-release"))
    parser.add_argument("--start", default="2024-03-01")
    parser.add_argument("--end", default="2026-12-09")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    provider = LocalTushareProvider(args.root)
    project = Path(__file__).resolve().parents[1]
    signals = {}
    for strategy_id, builder in SLEEVES:
        print("build", strategy_id, flush=True)
        frame, _notes = builder(project, args.start, args.end, data_provider=provider)
        if frame.empty:
            raise SystemExit(f"{strategy_id} produced no signals")
        signals[strategy_id] = frame
        print(strategy_id, int(frame["signal_date"].nunique()), int(len(frame)), flush=True)

    prices = pd.read_parquet(
        args.root / "data" / "stocks" / "stock_daily_full.parquet",
        columns=["stock_code", "trade_date", "close", "vwap"],
    )
    prices["trade_date"] = pd.to_datetime(prices["trade_date"])
    prices["stock_code"] = prices["stock_code"].astype(str)
    close = prices.pivot(index="trade_date", columns="stock_code", values="close").sort_index()
    vwap = prices.pivot(index="trade_date", columns="stock_code", values="vwap").sort_index()
    # Tushare amount is in thousands of yuan and volume is in lots of 100 shares,
    # so the raw amount/volume ratio is one tenth of the quote. Scale it back
    # when that is what the file contains. VWAP-to-VWAP returns do not need this;
    # a path that mixes the close and VWAP does.
    ratio = float((vwap.iloc[-1] / close.iloc[-1]).median())
    if 0.05 < ratio < 0.2:
        vwap = vwap * 10.0
    calendar = [pd.Timestamp(day) for day in close.index if pd.Timestamp(args.start) <= pd.Timestamp(day) <= pd.Timestamp(args.end)]
    weight_path = args.root / "data" / "tushare" / "index_weight" / "csi300_pit.parquet"
    index_weights = pd.read_parquet(weight_path)
    index_weights["snapshot_date"] = pd.to_datetime(index_weights["snapshot_date"])
    index_weights["stock_code"] = index_weights["stock_code"].astype(str)
    schedules = {strategy_id: _schedules(frame, list(close.index), 20) for strategy_id, frame in signals.items()}
    results = {}
    for strategy_id, books in schedules.items():
        path = replay(books, close, vwap, calendar)
        results[strategy_id] = _metrics(path)
        print(strategy_id, results[strategy_id]["net"], results[strategy_id]["by_year"], flush=True)

    sleeve_weight = 1.0 / len(SLEEVES)

    def combined(day: pd.Timestamp) -> dict[str, float]:
        total: dict[str, float] = {}
        for strategy_id, _builder in SLEEVES:
            for code, weight in _held_at_close(schedules[strategy_id], day).items():
                total[code] = total.get(code, 0.0) + weight * sleeve_weight
        return total

    combo_books = []
    # Represent the summed book as one schedule so the same replay prices it.
    # Rebuild segments wherever any sleeve changes its close-of-day holdings.
    segment_start = None
    segment_weights: dict[str, float] | None = None
    for day in calendar:
        weights = combined(day)
        if segment_weights is None:
            if weights:
                segment_start, segment_weights = day, weights
            continue
        if weights != segment_weights:
            combo_books.append((segment_start, day, segment_weights))
            segment_start = day if weights else None
            segment_weights = weights or None
    if segment_start is not None and segment_weights:
        combo_books.append((segment_start, calendar[-1] + pd.Timedelta(days=1), segment_weights))
    combo = replay(combo_books, close, vwap, calendar)
    results["equal_weight_five"] = _metrics(combo)
    bench = _benchmark(close, index_weights, calendar)
    # Align the benchmark to the same sessions as the sleeves.
    bench = bench.loc[bench["trade_date"].between(combo["trade_date"].iloc[0], combo["trade_date"].iloc[-1])]
    results["csi300_hold"] = _metrics(bench.reset_index(drop=True))
    print("combo", results["equal_weight_five"]["net"], results["equal_weight_five"]["by_year"], flush=True)
    print("bench", results["csi300_hold"]["net"], results["csi300_hold"]["by_year"], flush=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(results, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
