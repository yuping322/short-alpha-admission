"""Resolve the last two completed New York sessions for the hosted C2 check."""
from __future__ import annotations

import csv
import io
import json
import math
import urllib.request

import pandas as pd


def expected_closes(day: str) -> pd.Series:
    import exchange_calendars

    calendar = exchange_calendars.get_calendar("XNYS")
    end = pd.Timestamp(day) - pd.Timedelta(days=1)
    dates = calendar.sessions_in_range(end - pd.Timedelta(days=14), end)[-2:]
    if len(dates) != 2:
        raise ValueError(f"Expected two prior US sessions for {day}")
    return pd.Series([calendar.session_close(d) for d in dates], index=dates)


def _read(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=6) as response:
        return response.read()


def _alternate(symbol: str, sessions: pd.Series) -> pd.DataFrame:
    if symbol == "^VIX":
        raw = _read("https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv")
        rows = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
        expected = {d.strftime("%m/%d/%Y"): d for d in sessions.index}
        return pd.DataFrame([
            {"trade_date": expected[row["DATE"]], "close": row["CLOSE"]}
            for row in rows if row["DATE"] in expected
        ])

    # The period-based history can lag the regular-session close in chart metadata.
    raw = _read("https://query2.finance.yahoo.com/v8/finance/chart/SPY?interval=1d&range=1mo")
    chart = json.loads(raw)["chart"]["result"][0]
    meta = chart["meta"]
    if meta["symbol"] != "SPY" or meta["currency"] != "USD":
        raise ValueError("Unexpected SPY response")
    stamps = pd.to_datetime(chart["timestamp"], unit="s", utc=True)
    dates = stamps.tz_convert("America/New_York").normalize().tz_localize(None)
    frame = pd.DataFrame({"trade_date": dates, "close": chart["indicators"]["quote"][0]["close"]})
    close = sessions.iloc[-1]
    stamp = pd.Timestamp(meta["regularMarketTime"], unit="s", tz="UTC")
    if stamp == close:
        # The published closing print is usable even if the daily bar is not posted yet.
        frame = frame.loc[frame.trade_date != sessions.index[-1]]
        frame.loc[len(chart["timestamp"])] = [sessions.index[-1], meta["regularMarketPrice"]]
    return frame


def _pair(frame: pd.DataFrame, sessions: pd.Series) -> pd.DataFrame:
    prices = frame.set_index("trade_date")["close"].reindex(sessions.index)
    values = pd.to_numeric(prices, errors="raise")
    if not all(math.isfinite(x) and x > 0 for x in values):
        raise ValueError("Missing or invalid settlement prices")
    return pd.DataFrame({"trade_date": sessions.index, "close": values.to_numpy()})


def fetch_us_closes(day: str, start: str, history) -> tuple[dict, dict]:
    """Never roll back to a stale common date or splice returns across vendors."""
    sessions = expected_closes(day)
    frames, sources = {}, {}
    for symbol in ("SPY", "^VIX"):
        try:
            frame = history(symbol, start, day, tz_convert="America/New_York", retries=1)
            frames[symbol] = _pair(frame, sessions)
            sources[symbol] = "yahoo_history"
        except (RuntimeError, OSError, KeyError, ValueError, TypeError):
            try:
                frames[symbol] = _pair(_alternate(symbol, sessions), sessions)
            except (RuntimeError, OSError, KeyError, ValueError, TypeError, IndexError) as exc:
                raise RuntimeError(
                    f"C2 missing {symbol} closes for {sessions.index[0].date()} and {sessions.index[1].date()}"
                ) from exc
            sources[symbol] = "cboe_history" if symbol == "^VIX" else "yahoo_chart"
    return frames, sources
