"""Offline import of unadjusted A-share daily data for the isolated replay."""

from __future__ import annotations

import argparse
from pathlib import Path
import pandas as pd
import numpy as np

from short_alpha_admission.infrastructure.files import (
    atomic_write_csv,
    atomic_write_parquet,
    atomic_write_json,
    sha256_file,
)


def prepare(bars, limits=None):
    raw = bars.rename(
        columns={
            "code": "stock_code",
            "date": "trade_date",
            "amount": "amount_cny",
            "pctChg": "pct_change",
            "isST": "is_st_pit",
        }
    ).copy()
    raw["trade_date"] = pd.to_datetime(raw.trade_date)
    key = ["stock_code", "trade_date"]
    if raw.empty or raw.duplicated(key).any() or raw[key].isna().any().any():
        raise ValueError("invalid quote keys")
    for column in [
        "open",
        "high",
        "low",
        "close",
        "preclose",
        "amount_cny",
        "volume",
        "pct_change",
        "is_st_pit",
        "tradestatus",
    ]:
        raw[column] = pd.to_numeric(raw[column], errors="raise")
    if not raw.is_st_pit.isin([0, 1]).all() or not raw.tradestatus.isin([0, 1]).all():
        raise ValueError("unknown trade/ST status")
    if (
        not np.isfinite(
            raw[["open", "high", "low", "close", "preclose", "volume", "amount_cny"]]
        )
        .all()
        .all()
    ):
        raise ValueError("nonfinite quotes")
    if not (
        raw.open.between(raw.low, raw.high)
        & raw.close.between(raw.low, raw.high)
        & raw.low.gt(0)
    ).all():
        raise ValueError("inconsistent OHLC")
    if (
        raw.volume.lt(0)
        | raw.amount_cny.lt(0)
        | raw.volume.eq(0).ne(raw.amount_cny.eq(0))
    ).any():
        raise ValueError("invalid turnover")
    raw["is_st_pit"] = raw.is_st_pit.astype(bool)
    if (
        not raw.close.gt(0).all()
        or not raw.preclose.gt(0).all()
        or not np.isfinite(raw["pct_change"]).all()
    ):
        raise ValueError("missing adjusted returns or prices")
    active = raw.tradestatus.eq(1)
    if (
        not raw.volume.gt(0).eq(active).all()
        or not raw.loc[active, "amount_cny"].gt(0).all()
    ):
        raise ValueError("trade status inconsistent with turnover")
    raw["vwap"] = raw.amount_cny / raw.volume.where(active)
    if (
        not raw.loc[active, "vwap"]
        .between(raw.low[active] - 0.005, raw.high[active] + 0.005)
        .all()
    ):
        raise ValueError("check turnover units or inconsistent OHLC")
    if limits is not None:
        limits = limits.copy()
        limits["trade_date"] = pd.to_datetime(limits.trade_date)
        raw = raw.merge(
            limits[key + ["up_limit", "down_limit"]], on=key, how="left", validate="1:1"
        )
    else:
        # Narrow reconstruction for the December audit only. Reject other periods,
        # unrecognised boards and special trading days rather than guessing.
        if (
            not raw.trade_date.between("2026-10-01", "2026-12-31").all()
            or not raw.stock_code.str.fullmatch(
                r"(?:sh\.(?:60\d|688)|sz\.(?:00\d|30\d))\d{3}"
            ).all()
        ):
            raise ValueError("supply a point-in-time limit table")
        rate = np.where(raw.stock_code.str.startswith(("sh.688", "sz.30")), 20, 10)
        cents = np.rint(raw.preclose * 100).astype("int64")
        for name, sign in [("down_limit", -1), ("up_limit", 1)]:
            raw[name] = (cents * (100 + sign * rate) + 50) // 100 / 100
    if not (
        raw.down_limit.gt(0)
        & np.isfinite(raw.up_limit)
        & raw.low.ge(raw.down_limit)
        & raw.high.le(raw.up_limit)
    ).all():
        raise ValueError(
            "bounds conflict with actual quotes, require verified daily limits"
        )
    return raw.sort_values(key).reset_index(drop=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--quotes", type=Path, required=True)
    p.add_argument("--limits", type=Path)
    p.add_argument("--benchmark", default="sh.000906")
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    files = sorted(
        x for x in args.quotes.glob("s*.csv") if not x.name.startswith("sh.000")
    )
    quotes = pd.concat([pd.read_csv(x) for x in files], ignore_index=True)
    bars = prepare(quotes, pd.read_csv(args.limits) if args.limits else None)
    calendar = args.quotes / "calendar.csv"
    index = args.quotes / (args.benchmark + ".csv")
    days = pd.read_csv(calendar).rename(
        columns={"calendar_date": "trade_date", "is_trading_day": "is_open"}
    )
    ref = pd.read_csv(index)
    dates = pd.to_datetime(days.trade_date)
    if (
        days.empty
        or not days.is_open.isin([0, 1]).all()
        or not pd.DatetimeIndex(dates).equals(pd.date_range(dates.min(), dates.max()))
    ):
        raise ValueError("incomplete daily calendar")
    opened = dates[days.is_open.eq(1)]
    if (
        not bars.trade_date.isin(opened).all()
        or not pd.to_datetime(ref.date).isin(opened).all()
    ):
        raise ValueError("quote outside exchange calendar")
    if (
        ref.empty
        or not ref.code.eq(args.benchmark).all()
        or ref.date.duplicated().any()
        or not np.isfinite(ref.pctChg).all()
    ):
        raise ValueError("invalid index data")
    benchmark = pd.DataFrame(
        dict(trade_date=ref.date, benchmark_return=ref.pctChg / 100)
    )
    dest = args.output
    dest.mkdir(parents=True, exist_ok=False)
    atomic_write_csv(days, dest / "calendar.csv")
    atomic_write_csv(benchmark, dest / "benchmark.csv")
    atomic_write_parquet(bars, dest / "bars.parquet")
    sources = [*files, calendar, index] + ([args.limits] if args.limits else [])
    atomic_write_json(
        dest / "market.json",
        dict(
            symbols=bars.stock_code.nunique(),
            rows=len(bars),
            index=args.benchmark,
            limits="supplied" if args.limits else "estimated_2026Q4",
            sources={x.name: sha256_file(x) for x in sources},
        ),
    )


if __name__ == "__main__":
    main()
