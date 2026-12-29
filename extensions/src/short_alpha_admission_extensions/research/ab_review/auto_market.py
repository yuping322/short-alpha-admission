"""Build a fresh, bounded Tushare market snapshot for the weekly paper replay."""

from __future__ import annotations

from contextlib import nullcontext
import os
from datetime import date, timedelta
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import sleep

import numpy as np
import pandas as pd

from short_alpha_admission.data import is_a_share_stock_code
from short_alpha_admission.infrastructure.files import (
    atomic_write_csv,
    atomic_write_json,
    atomic_write_parquet,
    sha256_file,
)
from ..paper_review.market import prepare

_INDEX = "000906.SH"
_QUOTE = "ts_code,trade_date,open,high,low,close,pre_close,vol,amount,pct_chg"
_LIMIT = "ts_code,trade_date,pre_close,up_limit,down_limit"


class TushareClient:
    """Use the HTTPS JSON API. Never persist credentials or echo vendor errors."""

    def __init__(self):
        import requests

        self.token = os.environ.get("TUSHARE_TOKEN", "").strip()
        if not self.token:
            raise ValueError("TUSHARE_TOKEN required for historical replay")

        self.session = requests.Session()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.session.close()

    def query(self, api_name, *, fields, **params):
        import requests

        for attempt in range(3):
            try:
                result = self.session.post(
                    "https://api.tushare.pro",
                    json=dict(
                        api_name=api_name,
                        token=self.token,
                        params=params,
                        fields=fields,
                    ),
                    allow_redirects=False,
                    timeout=(10, 45),
                )
                if result.status_code < 500 and result.status_code != 429:
                    reply = result.json()
                    if result.status_code != 200 or reply.get("code") != 0:
                        raise RuntimeError(f"{api_name} request rejected")
                    data = reply["data"]
                    frame = pd.DataFrame(data["items"], columns=data["fields"])
                    frame.attrs["has_more"] = data.get("has_more", False)
                    return frame
            except (
                requests.RequestException,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
            ):
                pass
            if attempt < 2:
                sleep(3 * (attempt + 1))
        raise RuntimeError(f"{api_name} data unavailable")


def _dates(frame, field):
    days = pd.to_datetime(frame[field].astype(str), format="%Y%m%d")
    if days.hasnans or days.duplicated().any():
        raise ValueError(f"invalid {field} coverage")
    return days


def _calendar(api, start, end):
    params = dict(start_date=start.strftime("%Y%m%d"), end_date=end.strftime("%Y%m%d"))
    cal = api.query("trade_cal", exchange="SSE", fields="cal_date,is_open", **params)
    days = pd.DataFrame(
        dict(trade_date=_dates(cal, "cal_date"), is_open=pd.to_numeric(cal.is_open))
    ).sort_values("trade_date")
    if not days.is_open.isin([0, 1]).all() or not pd.DatetimeIndex(
        days.trade_date
    ).equals(pd.date_range(start, end)):
        raise ValueError("incomplete SSE calendar")
    days["is_open"] = days.is_open.astype(int)
    opened = pd.DatetimeIndex(days.loc[days.is_open.eq(1), "trade_date"])
    idx = api.query(
        "index_daily", ts_code=_INDEX, fields="ts_code,trade_date,pct_chg", **params
    )
    returns = pd.to_numeric(idx.pct_chg) / 100
    benchmark = pd.DataFrame(
        dict(trade_date=_dates(idx, "trade_date"), benchmark_return=returns)
    ).sort_values("trade_date")
    if (
        not idx.ts_code.eq(_INDEX).all()
        or not np.isfinite(returns).all()
        or opened.empty
        or not pd.DatetimeIndex(benchmark.trade_date).equals(opened)
    ):
        raise ValueError("incomplete benchmark")
    return days, benchmark


def _section(api, endpoint, fields, day, *, limit, **params):
    # stk_limit includes non-equities and can exceed one page.
    pages = []
    for offset in range(0, 5 * limit, limit):
        batch = api.query(
            endpoint,
            trade_date=day,
            fields=fields,
            limit=limit,
            offset=offset,
            **params,
        )
        if batch.empty:
            if not pages or pages[-1].attrs.get("has_more"):
                raise ValueError(f"missing {endpoint} for {day}")
            break
        if (
            not batch.trade_date.eq(day).all()
            or batch.ts_code.isna().any()
            or not set(fields.split(",")) <= set(batch)
        ):
            raise ValueError(f"invalid {endpoint} for {day}")
        pages.append(batch)
        if not batch.attrs.get("has_more") and len(batch) < limit:
            break
        if len(batch) != limit:
            raise ValueError(f"incomplete {endpoint} page for {day}")
    else:
        raise ValueError(f"truncated {endpoint} for {day}")
    return pd.concat(pages, ignore_index=True).set_index(
        "ts_code", verify_integrity=True
    )


def _one_day(api, codes, stamp):
    day = stamp.strftime("%Y%m%d")
    quotes = _section(api, "daily", _QUOTE, day, limit=6000)
    limits = _section(api, "stk_limit", _LIMIT, day, limit=5800)
    st = _section(api, "stock_st", "ts_code,trade_date", day, limit=1000)
    if not codes.keys() <= set(limits.index):
        raise ValueError(f"missing historical limits for {day}")
    rows = quotes.reindex(list(codes)).copy()
    prices = limits.loc[list(codes)]
    missing = rows.index.difference(quotes.index)
    rows["tradestatus"] = 1
    if len(missing):
        halted = _section(
            api,
            "suspend_d",
            "ts_code,trade_date,suspend_timing,suspend_type",
            day,
            limit=5000,
            suspend_type="S",
        )
        all_day = halted.suspend_type.eq("S") & halted.suspend_timing.fillna("").eq("")
        if not set(missing) <= set(halted.index[all_day]):
            raise ValueError(f"missing quotes without full-day suspension for {day}")
        # No trade took place. Mark at that day's supplied exchange reference.
        for column in ("open", "high", "low", "close", "pre_close"):
            rows.loc[missing, column] = prices.loc[missing, "pre_close"]
        rows.loc[missing, ["tradestatus", "vol", "amount", "pct_chg"]] = 0
    rows["is_st_pit"] = rows.index.isin(st.index)
    rows["stock_code"] = rows.index.map(codes)
    rows["trade_date"] = stamp
    shares = pd.to_numeric(rows.pop("vol")) * 100
    if not np.isclose(shares, shares.round(), atol=1e-5, rtol=0).all():
        raise ValueError(f"invalid share units for {day}")
    rows["volume"] = shares.round().astype("int64")
    rows["amount_cny"] = pd.to_numeric(rows.pop("amount")) * 1_000
    for key in ("up_limit", "down_limit"):
        rows[key] = pd.to_numeric(prices[key])
    return rows.rename(columns={"pre_close": "preclose", "pct_chg": "pct_change"})


def prepare_market(
    symbols: list[str], start: date, end: date, output: Path, *, api=None
) -> None:
    """start and end are inclusive book dates. Add 45 calendar days of prehistory."""
    if output.exists():
        raise FileExistsError(output)
    if (
        start > end
        or not symbols
        or not all(
            re.fullmatch(r"(sh|sz|bj)\.\d{6}", code) and is_a_share_stock_code(code)
            for code in symbols
        )
    ):
        raise ValueError("invalid market dates or symbols")
    codes = {f"{s[3:]}.{s[:2].upper()}": s for s in sorted(set(symbols))}
    with TushareClient() if api is None else nullcontext(api) as client:
        calendar, benchmark = _calendar(client, start - timedelta(days=45), end)
        quotes = pd.concat(
            [_one_day(client, codes, day) for day in benchmark.trade_date],
            ignore_index=True,
        )
    limits = quotes[["stock_code", "trade_date", "up_limit", "down_limit"]]
    bars = prepare(quotes.drop(columns=["up_limit", "down_limit"]), limits)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as scratch:
        tmp = Path(scratch) / "market"
        tmp.mkdir()
        atomic_write_csv(calendar, tmp / "calendar.csv")
        atomic_write_csv(benchmark, tmp / "benchmark.csv")
        atomic_write_parquet(bars, tmp / "bars.parquet")
        atomic_write_json(
            tmp / "market.json",
            dict(
                symbols=len(codes),
                rows=len(bars),
                index="sh.000906",
                provider="tushare",
                limits="supplied",
                st="stock_st",
                suspension="suspend_d",
                warmup_calendar_days=45,
                sources={p.name: sha256_file(p) for p in sorted(tmp.iterdir())},
            ),
        )
        if output.exists():
            raise FileExistsError(output)
        tmp.rename(output)
