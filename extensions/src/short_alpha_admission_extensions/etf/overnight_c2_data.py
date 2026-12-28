"""Local cache & incremental refresh helpers for SAA orthogonal sleeves:
- ``etf_us_overnight_panic_c2_v1`` (C2: 159915.SZ + 511260.SH + 511360.SH + SPY + ^VIX)
- ``idx_rebal_semiannual_v1`` (Engine 8: semi-annual CSI 1000 / CSI 300 rebalance events)

Data layout under ``<data_root>/orthogonal/``:
- ``c2_inputs/etf_closes.parquet`` (columns: trade_date, 159915.SZ, 511260.SH, 511360.SH)
- ``c2_inputs/etf_opens.parquet``  (columns: trade_date, 159915.SZ, 511260.SH, 511360.SH)
- ``c2_inputs/us_macro.parquet``   (columns: trade_date, SPY, VIX)
- ``index_rebalance_events.csv``   (columns: trade_date/ann_date, index_code, stock_code, adv20_cny, pre20_ret, is_st)
"""
from __future__ import annotations

import json
import math
import time
from datetime import date
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import pandas as pd

from short_alpha_admission.infrastructure.files import atomic_write_parquet

UA = "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"

C2_STRATEGY_ID = "etf_us_overnight_panic_c2_v1"
E8_STRATEGY_ID = "idx_rebal_semiannual_v1"

C2_ETF_SYMBOLS: dict[str, str] = {
    "159915.SZ": "159915.SZ",
    "511260.SH": "511260.SS",
    "511360.SH": "511360.SS",
}


def c2_inputs_dir(data_root: Path) -> Path:
    return Path(data_root) / "orthogonal" / "c2_inputs"


def engine8_events_path(data_root: Path) -> Path:
    return Path(data_root) / "orthogonal" / "index_rebalance_events.csv"


def _validate_http_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Unsupported or invalid URL scheme: {url!r}")
    return url


def _fetch_yahoo_ohlc(symbol: str, start: str, end: str, *, tz_convert: str | None = None, retries: int = 3) -> pd.DataFrame:
    t1 = int(pd.Timestamp(start).timestamp())
    t2 = int((pd.Timestamp(end) + pd.Timedelta(days=3)).timestamp())
    safe_sym = urllib.parse.quote(str(symbol).strip(), safe="^.-")
    url = _validate_http_url(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{safe_sym}?period1={t1}&period2={t2}&interval=1d"
    )
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=20) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            res = payload["chart"]["result"][0]
            ts = res.get("timestamp") or []
            if not ts:
                return pd.DataFrame(columns=["trade_date", "open", "close"])
            q = res["indicators"]["quote"][0]
            dt_idx = pd.to_datetime(ts, unit="s", utc=True)
            if tz_convert:
                dt_idx = dt_idx.tz_convert(tz_convert)
            dt_idx = dt_idx.normalize().tz_localize(None)
            df = pd.DataFrame({
                "trade_date": dt_idx,
                "open": pd.to_numeric(pd.Series(q.get("open", [None] * len(ts))), errors="coerce"),
                "close": pd.to_numeric(pd.Series(q.get("close", [None] * len(ts))), errors="coerce"),
            })
            df = df.dropna(subset=["close"]).drop_duplicates(subset=["trade_date"], keep="last").sort_values("trade_date")
            return df.reset_index(drop=True)
        except Exception as exc:  # pragma: no cover - network retry path
            last_exc = exc
            time.sleep(0.8 * (attempt + 1))
    raise RuntimeError(f"Failed fetching Yahoo OHLC for {symbol}: {last_exc}")


def _merge_panel(existing_path: Path, fresh: pd.DataFrame) -> pd.DataFrame:
    if existing_path.is_file():
        try:
            old = pd.read_parquet(existing_path)
            old["trade_date"] = pd.to_datetime(old["trade_date"], errors="coerce")
            old = old.dropna(subset=["trade_date"]).set_index("trade_date")
        except Exception:
            old = pd.DataFrame()
    else:
        old = pd.DataFrame()
    if fresh.empty:
        return old.reset_index() if not old.empty else pd.DataFrame(columns=["trade_date"])
    new = fresh.copy()
    new["trade_date"] = pd.to_datetime(new["trade_date"], errors="coerce")
    new = new.dropna(subset=["trade_date"]).set_index("trade_date")
    combined = new.combine_first(old).sort_index()
    combined.index.name = "trade_date"
    return combined.reset_index()


def _valid_pair(open_price: Any, close_price: Any) -> bool:
    try:
        return all(math.isfinite(float(v)) and float(v) > 0 for v in (open_price, close_price))
    except (TypeError, ValueError):
        return False


def _target_etf_quote(code: str, day: str, token: str | None) -> tuple[float, float, str]:
    """Use only an exact-session, unadjusted open/close pair. Never carry prices forward."""
    day_iso = date.fromisoformat(str(day).strip()).isoformat()
    if token:
        try:
            from qdata.providers.daily_refresh import tushare_client

            date_key = day_iso.replace("-", "")
            frame = tushare_client(token, timeout=15).fund_daily(
                ts_code=code, trade_date=date_key, fields="ts_code,trade_date,open,close",
            )
            rows = frame[(frame["ts_code"] == code) & (frame["trade_date"].astype(str) == date_key)]
            if len(rows) == 1:
                pair = rows.iloc[0]
                if _valid_pair(pair["open"], pair["close"]):
                    return float(pair["open"]), float(pair["close"]), "tushare_fund_daily"
        except Exception:
            # Do not log client exceptions containing credentials.
            pass

    number, exchange = code.split(".")
    symbol = urllib.parse.quote(exchange.lower() + number, safe="")
    url = _validate_http_url(
        "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"
        f"?param={symbol},day,{day_iso},{day_iso},5,"
    )
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=15) as resp:
        payload = json.load(resp)
    matches = [r for r in payload["data"][symbol]["day"] if len(r) >= 3 and r[0] == day_iso]
    if len(matches) != 1 or not _valid_pair(matches[0][1], matches[0][2]):
        raise ValueError(f"no valid raw ETF bar for {code} on {day_iso}")
    return float(matches[0][1]), float(matches[0][2]), "tencent_day"


def refresh_overnight_c2_inputs(
    data_root: Path,
    *,
    start: str = "2019-01-01",
    end: str,
    token: str | None = None,
) -> dict[str, Any]:
    """Incrementally fetch & cache C2 ETF OHLC + US SPY/^VIX closes under ``data_root/orthogonal/c2_inputs``."""
    target = pd.Timestamp(end).normalize()
    out_dir = c2_inputs_dir(data_root)
    out_dir.mkdir(parents=True, exist_ok=True)

    closes_map: dict[str, pd.Series] = {}
    opens_map: dict[str, pd.Series] = {}
    errors: list[str] = []

    sources: dict[str, str] = {}
    for saa_code, yf_sym in C2_ETF_SYMBOLS.items():
        try:
            df = _fetch_yahoo_ohlc(yf_sym, start, end, tz_convert="Asia/Shanghai")
            history = df.loc[df["trade_date"] <= target].set_index("trade_date").copy()
        except Exception as exc:
            errors.append(f"{saa_code}:yahoo:{type(exc).__name__}")
            history = pd.DataFrame(columns=["open", "close"], index=pd.DatetimeIndex([], name="trade_date"))
        if target in history.index and _valid_pair(history.at[target, "open"], history.at[target, "close"]):
            sources[saa_code] = "yahoo"
        else:
            try:
                opening, closing, source = _target_etf_quote(saa_code, target.date().isoformat(), token)
            except Exception as exc:
                errors.append(f"{saa_code}:target:{type(exc).__name__}")
                continue
            history.loc[target, ["open", "close"]] = [opening, closing]
            sources[saa_code] = source
        closes_map[saa_code] = history["close"].astype(float)
        opens_map[saa_code] = history["open"].astype(float)

    missing = sorted(set(C2_ETF_SYMBOLS) - set(sources))
    if missing:
        raise RuntimeError(f"C2 missing exact ETF open/close on {end}: {missing}. Sources: {sources}. Errors: {errors}")

    us_map: dict[str, pd.Series] = {}
    for col, yf_sym in (("SPY", "SPY"), ("VIX", "^VIX")):
        try:
            df = _fetch_yahoo_ohlc(yf_sym, start, end, tz_convert="America/New_York")
            if not df.empty:
                us_map[col] = df.set_index("trade_date")["close"]
        except Exception as exc:
            errors.append(f"{col}:{exc}")

    etf_closes_path = out_dir / "etf_closes.parquet"
    etf_opens_path = out_dir / "etf_opens.parquet"
    us_macro_path = out_dir / "us_macro.parquet"

    if closes_map:
        fresh_c = pd.DataFrame(closes_map).reset_index().rename(columns={"index": "trade_date"})
        merged_c = _merge_panel(etf_closes_path, fresh_c)
        atomic_write_parquet(merged_c, etf_closes_path)
    if opens_map:
        fresh_o = pd.DataFrame(opens_map).reset_index().rename(columns={"index": "trade_date"})
        merged_o = _merge_panel(etf_opens_path, fresh_o)
        atomic_write_parquet(merged_o, etf_opens_path)
    if us_map:
        fresh_u = pd.DataFrame(us_map).reset_index().rename(columns={"index": "trade_date"})
        merged_u = _merge_panel(us_macro_path, fresh_u)
        atomic_write_parquet(merged_u, us_macro_path)

    all_etfs_ok = set(C2_ETF_SYMBOLS.keys()).issubset(closes_map.keys())
    all_us_ok = {"SPY", "VIX"}.issubset(us_map.keys())
    status = (
        "COMPLETE"
        if (not errors and all_etfs_ok and all_us_ok)
        else ("DEGRADED" if (etf_closes_path.is_file() and us_macro_path.is_file()) else "FAILED")
    )
    return {
        "status": status,
        "c2_dir": str(out_dir),
        "etf_symbols_fetched": sorted(closes_map.keys()),
        "etf_target_sources": sources,
        "etf_target_date": target.date().isoformat(),
        "us_series_fetched": sorted(us_map.keys()),
        "errors": errors,
    }


def load_overnight_c2_inputs_from_root(
    data_root: Path,
    *,
    start: str | None = None,
    end: str | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame | None, pd.Series, pd.Series]:
    """Load cached ``(etf_closes, etf_opens, spy_close, vix_close)`` from ``data_root/orthogonal/c2_inputs``."""
    base = c2_inputs_dir(data_root)
    c_path = base / "etf_closes.parquet"
    o_path = base / "etf_opens.parquet"
    u_path = base / "us_macro.parquet"
    if not (c_path.is_file() and u_path.is_file()):
        return pd.DataFrame(), None, pd.Series(dtype=float), pd.Series(dtype=float)

    def _read_indexed(path: Path) -> pd.DataFrame:
        df = pd.read_parquet(path)
        df["trade_date"] = pd.to_datetime(df["trade_date"], errors="coerce")
        df = df.dropna(subset=["trade_date"]).drop_duplicates(subset=["trade_date"], keep="last").set_index("trade_date").sort_index()
        if start:
            # Keep 90 calendar days of lookback so MA60 / rolling signals warm up cleanly
            warm = pd.Timestamp(start) - pd.Timedelta(days=120)
            df = df.loc[df.index >= warm]
        if end:
            df = df.loc[df.index <= pd.Timestamp(end)]
        return df

    closes = _read_indexed(c_path)
    opens = _read_indexed(o_path) if o_path.is_file() else None
    us = _read_indexed(u_path)
    spy = pd.to_numeric(us["SPY"], errors="coerce").dropna() if "SPY" in us.columns else pd.Series(dtype=float)
    vix = pd.to_numeric(us["VIX"], errors="coerce").dropna() if "VIX" in us.columns else pd.Series(dtype=float)
    return closes, opens, spy, vix


def _normalize_stock_code(code: Any) -> str:
    s = str(code).strip().upper()
    if "." in s:
        return s
    c6 = s.zfill(6)
    return f"{c6}.SH" if c6.startswith(("6", "9")) else f"{c6}.SZ"


def load_index_rebalance_events_from_root(
    data_root: Path,
    *,
    start: str | None = None,
    end: str | None = None,
) -> pd.DataFrame:
    """Load & normalize Engine 8 semi-annual index rebalance announcements from ``data_root/orthogonal/``."""
    csv_path = engine8_events_path(data_root)
    pq_path = csv_path.with_suffix(".parquet")
    if pq_path.is_file():
        df = pd.read_parquet(pq_path)
    elif csv_path.is_file():
        df = pd.read_csv(csv_path)
    else:
        return pd.DataFrame()

    if df.empty:
        return pd.DataFrame()

    out = df.copy()
    if "index_code" not in out.columns and "index" in out.columns:
        out["index_code"] = out["index"]
    if "stock_code" not in out.columns and "code" in out.columns:
        out["stock_code"] = out["code"]
    if "trade_date" not in out.columns and "ann_date" in out.columns:
        out["trade_date"] = out["ann_date"]
    if "adv20_cny" not in out.columns:
        # Fail-closed: never fabricate liquidity when adv20_cny is absent
        out["adv20_cny"] = float("nan")
    if "is_st" not in out.columns:
        if "unbuyable" in out.columns:
            out["is_st"] = out["unbuyable"].astype(str).str.lower().isin(["true", "1"])
        else:
            out["is_st"] = False

    required = {"trade_date", "index_code", "stock_code", "adv20_cny", "pre20_ret"}
    if not required.issubset(out.columns):
        return pd.DataFrame()

    out["trade_date"] = pd.to_datetime(out["trade_date"], errors="coerce")
    out = out.dropna(subset=["trade_date"]).copy()
    out["index_code"] = out["index_code"].astype(str).str.slice(0, 6).str.zfill(6)
    out["stock_code"] = out["stock_code"].map(_normalize_stock_code)
    out["adv20_cny"] = pd.to_numeric(out["adv20_cny"], errors="coerce")
    out["pre20_ret"] = pd.to_numeric(out["pre20_ret"], errors="coerce")

    if start:
        out = out.loc[out["trade_date"].ge(pd.Timestamp(start) - pd.Timedelta(days=30))]
    if end:
        out = out.loc[out["trade_date"].le(pd.Timestamp(end))]
    return out.reset_index(drop=True)


def refresh_orthogonal_inputs(
    data_root: Path,
    *,
    roster: list[str] | tuple[str, ...],
    trade_date: str,
    token: str | None = None,
    refresh: bool = True,
) -> dict[str, Any]:
    """Ensure C2 and Engine 8 local inputs are refreshed & auditable for any profile using them."""
    roster_set = set(roster)
    summary: dict[str, Any] = {"c2_status": "NOT_USED", "engine8_status": "NOT_USED"}

    if C2_STRATEGY_ID in roster_set:
        if refresh:
            c2_res = refresh_overnight_c2_inputs(data_root, start="2019-01-01", end=trade_date, token=token)
            summary["c2_status"] = c2_res["status"]
            summary["c2_detail"] = c2_res
        else:
            c, _, spy, vix = load_overnight_c2_inputs_from_root(data_root)
            summary["c2_status"] = "CACHED" if (not c.empty and not spy.empty and not vix.empty) else "MISSING_CACHE"

    if E8_STRATEGY_ID in roster_set:
        ev = load_index_rebalance_events_from_root(data_root)
        summary["engine8_status"] = f"READY({len(ev)}_rows)" if not ev.empty else "EMPTY_NO_EVENTS_FILE"
        summary["engine8_path"] = str(engine8_events_path(data_root))
        if refresh:
            summary["engine8_status"] = check_engine8_day(data_root, trade_date)

    return summary


def check_engine8_day(data_root: Path, trade_date: str) -> str:
    from short_alpha_admission.refresh.index_notices import check_index_notices

    events = load_index_rebalance_events_from_root(data_root, end=trade_date)
    if not events.empty and events["trade_date"].eq(pd.Timestamp(trade_date)).any():
        return "EVENT_ROWS_REQUIRE_RECEIPT"
    try:
        return check_index_notices(data_root, trade_date)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # No receipt on failure. The normal allocated-source preflight stays strict.
        return f"NOTICE_CHECK_FAILED({type(exc).__name__})"
