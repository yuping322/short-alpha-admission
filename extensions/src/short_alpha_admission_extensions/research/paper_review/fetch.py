"""Explicitly request unadjusted public daily quotes for a reviewed symbol list."""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path
import re

import pandas as pd

from short_alpha_admission.infrastructure.files import atomic_write_csv


def download(provider, codes, start, end, through, output, benchmark):
    if not start <= end <= through or not codes:
        raise ValueError("invalid date range or empty symbol list")
    if (
        not all(re.fullmatch(r"s[hz]\.\d{6}", code) for code in codes)
        or not re.fullmatch(r"sh\.000\d{3}", benchmark)
        or benchmark in codes
    ):
        raise ValueError("invalid symbol")
    output.mkdir(exist_ok=False, parents=True)

    def save(result, name):
        if result.error_code != "0":
            raise ValueError(f"query failed {name}: {result.error_msg}")
        frame = result.get_data()
        if frame.empty or result.error_code != "0":
            raise ValueError(f"missing data for {name}")
        atomic_write_csv(frame, output / (name + ".csv"))

    if provider.login().error_code != "0":
        raise RuntimeError("market data login failed")
    try:
        save(
            provider.query_trade_dates(start_date=str(start), end_date=str(through)),
            "calendar",
        )
        columns = "date,code,open,high,low,close,preclose,volume,amount,pctChg"
        for code in [benchmark, *sorted(set(codes))]:
            fields = columns if code == benchmark else columns + ",tradestatus,isST"
            save(
                provider.query_history_k_data_plus(
                    code,
                    fields,
                    start_date=str(start),
                    end_date=str(end),
                    frequency="d",
                    adjustflag="3",
                ),
                code,
            )
    finally:
        provider.logout()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--symbols", type=Path, required=True)
    p.add_argument("--start", type=date.fromisoformat, required=True)
    p.add_argument("--end", type=date.fromisoformat, required=True)
    p.add_argument("--calendar-through", type=date.fromisoformat)
    p.add_argument("--benchmark", default="sh.000906")
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    import baostock

    download(
        baostock,
        pd.read_csv(args.symbols).stock_code.tolist(),
        args.start,
        args.end,
        args.calendar_through or args.end,
        args.output,
        args.benchmark,
    )


if __name__ == "__main__":
    main()
