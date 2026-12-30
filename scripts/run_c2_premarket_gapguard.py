#!/usr/bin/env python3
"""Pre-market 09:26 CST lightweight decision trigger for ``etf_us_overnight_panic_c2_v1``.

Runs before A-share continuous auction (09:26 Asia/Shanghai) for orthogonal hybrid profiles
(``live_ortho_hybrid_v0141`` and ``live_ortho_hybrid_v0143``, both allocating 20% to C2):
1. Checks latest US close strictly prior to today (SPY daily return <= -2.0% OR VIX daily return >= +15.0%).
2. If panic triggered, fetches ChiNext ETF (159915.SZ) 09:25 auction open price vs prior close:
   - open_gap <= +1.0% -> ``BUY_159915`` (decision only, no auction fill inferred)
   - open_gap >  +1.0% -> ``SKIP_GAP_GUARD`` (stay in Trend-Gated MA60 bond park)
3. If no panic triggered (or skipped by GapGuard), evaluates 511260.SH close vs MA60:
   - close >= MA60 -> ``PARK_511260`` (10Y Treasury ETF)
   - close < MA60 -> ``PARK_511360`` (Short-term FinBond ETF)
"""
from __future__ import annotations

import argparse
import math
import os
import urllib.parse
import urllib.request
from datetime import date, datetime
from pathlib import Path
from typing import Any
from short_alpha_admission.infrastructure.dates import SHANGHAI_TZ

import pandas as pd

from short_alpha_admission_extensions.etf.overnight_c2 import (
    DEFAULT_MA_WINDOW,
    DEFAULT_MAX_OPEN_GAP,
    DEFAULT_MAX_US_STALE_DAYS,
    DEFAULT_SPY_THRESH,
    DEFAULT_VIX_THRESH,
)
from short_alpha_admission_extensions.etf.overnight_c2_data import UA, _fetch_yahoo_ohlc


def _fetch_realtime_159915_quote(trade_date: str) -> dict[str, Any] | None:
    """Fetch 09:25 auction open & prev_close for 159915.SZ via Tencent qt API (fast, no token)."""
    url = "https://qt.gtimg.cn/q=sz159915"
    try:
        if urllib.parse.urlparse(url).scheme not in {"http", "https"}:
            raise ValueError(f"Disallowed URL scheme: {url}")
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("gbk", errors="ignore")
        parts = raw.split("~")
        if len(parts) > 30 and parts[30][:8] == trade_date.replace("-", ""):
            prev_close = float(parts[4])
            open_px = float(parts[5])
            last_px = float(parts[3])
            if (
                math.isfinite(prev_close) and prev_close > 0
                and math.isfinite(open_px) and open_px > 0
                and math.isfinite(last_px) and last_px > 0
            ):
                return {"prev_close": prev_close, "open": open_px, "last": last_px, "source": "tencent_qt"}
    except Exception:
        return None
    return None


def _prior_closes(series: pd.Series, day: pd.Timestamp, market_tz: str) -> pd.Series:
    """Compare local session labels, even when upstream provided UTC instants."""
    closes = pd.to_numeric(series, errors="coerce").copy()
    dates = pd.DatetimeIndex(closes.index)
    if dates.tz is not None:
        dates = dates.tz_convert(market_tz).tz_localize(None)
    closes.index = dates.normalize()
    prior = closes.loc[closes.index < day].sort_index()
    if prior.index.has_duplicates:
        return prior.iloc[0:0]
    return prior.where(prior.map(lambda price: pd.notna(price) and math.isfinite(price) and price > 0))


def evaluate_c2_premarket(
    *,
    trade_date: str,
    spy_series: pd.Series,
    vix_series: pd.Series,
    bond_511260_close: pd.Series,
    etf_159915_open: float | None = None,
    etf_159915_prev_close: float | None = None,
    spy_thresh: float = DEFAULT_SPY_THRESH,
    vix_thresh: float = DEFAULT_VIX_THRESH,
    max_open_gap: float = DEFAULT_MAX_OPEN_GAP,
) -> dict[str, Any]:
    """Pure, deterministic C2 09:25 GapGuard + MA60 bond-park decision engine."""
    ts = pd.Timestamp(trade_date)

    spy = _prior_closes(spy_series, ts, "America/New_York").tail(2)
    vix = _prior_closes(vix_series, ts, "America/New_York").tail(2)
    spy_prev = spy.pct_change(fill_method=None).dropna()
    vix_prev = vix.pct_change(fill_method=None).dropna()

    us_date = str(spy_prev.index[-1].date()) if not spy_prev.empty else None
    spy_ret = float(spy_prev.iloc[-1]) if not spy_prev.empty else None
    vix_ret = float(vix_prev.iloc[-1]) if not vix_prev.empty else None

    panic_triggered = bool(
        (spy_ret is not None and (spy_ret <= spy_thresh or math.isclose(spy_ret, spy_thresh, abs_tol=1e-15, rel_tol=0)))
        or (vix_ret is not None and (vix_ret >= vix_thresh or math.isclose(vix_ret, vix_thresh, abs_tol=1e-15, rel_tol=0)))
    )

    b_prev = _prior_closes(bond_511260_close, ts, "Asia/Shanghai").tail(DEFAULT_MA_WINDOW)
    ma60 = float(b_prev.mean()) if b_prev.count() == DEFAULT_MA_WINDOW else None
    last_511260 = float(b_prev.iloc[-1]) if not b_prev.empty and pd.notna(b_prev.iloc[-1]) else None
    park_etf = "511260.SH" if (last_511260 is not None and ma60 is not None and last_511260 >= ma60) else "511360.SH"
    park_action = "PARK_511260" if park_etf == "511260.SH" else "PARK_511360"

    open_gap: float | None = None
    if (
        etf_159915_open is not None
        and etf_159915_prev_close is not None
        and math.isfinite(float(etf_159915_open))
        and float(etf_159915_open) > 0.0
        and math.isfinite(float(etf_159915_prev_close))
        and float(etf_159915_prev_close) > 0.0
    ):
        open_gap = float(float(etf_159915_open) / float(etf_159915_prev_close) - 1.0)

    if (spy_prev.empty or vix_prev.empty or not spy.index.equals(vix.index)
            or (ts - spy_prev.index[-1]).days > DEFAULT_MAX_US_STALE_DAYS or ma60 is None):
        action = "DATA_UNAVAILABLE"
        target_etf = None
        reason = "Missing, stale or misaligned C2 data. No decision."
    elif not panic_triggered:
        action = park_action
        target_etf = park_etf
        reason = "US overnight calm (no panic trigger); hold Trend-Gated MA60 bond park."
    elif open_gap is None:
        action = "PENDING_0925_OPEN"
        target_etf = "159915.SZ"
        reason = "US overnight panic triggered; verify 159915.SZ 09:25 open gap <= +1.0% before buying."
    elif open_gap <= max_open_gap or math.isclose(open_gap, max_open_gap, abs_tol=1e-15, rel_tol=0):
        action = "BUY_159915"
        target_etf = "159915.SZ"
        reason = f"US overnight panic triggered and 159915.SZ open gap {open_gap*100:+.2f}% <= +{max_open_gap*100:.1f}%."
    else:
        action = "SKIP_GAP_GUARD"
        target_etf = park_etf
        reason = f"US overnight panic triggered, but 159915.SZ gap {open_gap*100:+.2f}% > +{max_open_gap*100:.1f}%; stay in {park_etf}."

    return {
        "trade_date": trade_date,
        "us_signal_date": us_date,
        "us_base_date": str(spy.index[0].date()) if len(spy) == 2 else None,
        "bond_signal_date": str(b_prev.index[-1].date()) if not b_prev.empty else None,
        "bond_observations": int(b_prev.count()),
        "spy_ret_1d_pct": round(spy_ret * 100.0, 2) if spy_ret is not None else None,
        "vix_ret_1d_pct": round(vix_ret * 100.0, 2) if vix_ret is not None else None,
        "panic_triggered": panic_triggered,
        "etf_159915_open": etf_159915_open,
        "etf_159915_prev_close": etf_159915_prev_close,
        "open_gap_pct": round(open_gap * 100.0, 2) if open_gap is not None else None,
        "bond_511260_last": round(last_511260, 4) if last_511260 is not None else None,
        "bond_511260_ma60": round(ma60, 4) if ma60 is not None else None,
        "action": action,
        "target_etf": target_etf,
        "sleeve_allocation": 0.20,
        "profiles": ["live_ortho_hybrid_v0141", "live_ortho_hybrid_v0143"],
        "reason": reason,
    }


def render_markdown(res: dict[str, Any]) -> str:
    lines = [
        f"## C2 Pre-Market 09:25 GapGuard Check ({res['trade_date']})",
        "",
        f"- **Action**: `{res['action']}` -> Target ETF: **`{res['target_etf']}`** (20% sleeve for `v0.1.41-B` & `v0.1.43-B`)",
        f"- **US Signal Date**: `{res['us_signal_date']}` | SPY 1d: `{res['spy_ret_1d_pct']}%` | VIX 1d: `{res['vix_ret_1d_pct']}%` | Panic Triggered: `{res['panic_triggered']}`",
        f"- **159915.SZ Gap**: `{res['open_gap_pct']}%` (open={res['etf_159915_open']}, prev_close={res['etf_159915_prev_close']})",
        f"- **Bond Park Gate (511260 vs MA60)**: `{res['bond_511260_last']}` vs `{res['bond_511260_ma60']}`",
        f"- **Reason**: {res['reason']}",
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pre-market 09:26 CST C2 GapGuard check")
    parser.add_argument("--date", default="", help="A-share trade date YYYY-MM-DD (defaults to Asia/Shanghai today)")
    parser.add_argument("--output-json", default="", help="Optional path to write JSON decision")
    parser.add_argument("--output-md", default="", help="Optional path to write Markdown summary")
    args = parser.parse_args(argv)

    trade_date = args.date.strip() or datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d")
    now = datetime.now(SHANGHAI_TZ)
    try:
        parsed_date = date.fromisoformat(trade_date)
    except ValueError:
        parser.error("Expected a non-future trade date in YYYY-MM-DD")
    if parsed_date.isoformat() != trade_date or trade_date > now.date().isoformat():
        parser.error("Expected a non-future trade date in YYYY-MM-DD")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        from run_daily_paper_ci import UNKNOWN_CALENDAR, check_a_share_trading_day

        is_open, reason = check_a_share_trading_day(trade_date, Path("data"))
        if reason == UNKNOWN_CALENDAR:
            raise RuntimeError(reason)
        if not is_open:
            print(f"Closed SSE session {trade_date}. Skipping C2.")
            return 0
    lookback_start = (pd.Timestamp(trade_date) - pd.Timedelta(days=140)).strftime("%Y-%m-%d")

    if os.environ.get("GITHUB_ACTIONS") == "true":
        from c2_us_sessions import fetch_us_closes

        frames, sources = fetch_us_closes(trade_date, lookback_start, _fetch_yahoo_ohlc)
        spy_df, vix_df = frames["SPY"], frames["^VIX"]
    else:
        sources = {"SPY": "yahoo_history", "^VIX": "yahoo_history"}
        spy_df = _fetch_yahoo_ohlc("SPY", lookback_start, trade_date, tz_convert="America/New_York")
        vix_df = _fetch_yahoo_ohlc("^VIX", lookback_start, trade_date, tz_convert="America/New_York")
    b_df = _fetch_yahoo_ohlc("511260.SS", lookback_start, trade_date, tz_convert="Asia/Shanghai")

    rt = _fetch_realtime_159915_quote(trade_date) if trade_date == now.date().isoformat() else None
    open_px = rt["open"] if rt else None
    prev_px = rt["prev_close"] if rt else None
    if open_px is None or prev_px is None:
        e_df = _fetch_yahoo_ohlc("159915.SZ", lookback_start, trade_date, tz_convert="Asia/Shanghai")
        if not e_df.empty:
            e_df = e_df.loc[pd.to_datetime(e_df["trade_date"]) <= pd.Timestamp(trade_date)]
        if len(e_df) >= 2:
            last_row = e_df.iloc[-1]
            if str(pd.Timestamp(last_row["trade_date"]).date()) == trade_date:
                raw_open = pd.to_numeric(pd.Series([last_row["open"]]), errors="coerce").iloc[0]
                raw_prev = pd.to_numeric(pd.Series([e_df.iloc[-2]["close"]]), errors="coerce").iloc[0]
                open_px = float(raw_open) if (pd.notna(raw_open) and math.isfinite(float(raw_open)) and float(raw_open) > 0.0) else None
                prev_px = float(raw_prev) if (pd.notna(raw_prev) and math.isfinite(float(raw_prev)) and float(raw_prev) > 0.0) else None

    res = evaluate_c2_premarket(
        trade_date=trade_date,
        spy_series=spy_df.set_index("trade_date")["close"] if not spy_df.empty else pd.Series(dtype=float),
        vix_series=vix_df.set_index("trade_date")["close"] if not vix_df.empty else pd.Series(dtype=float),
        bond_511260_close=b_df.set_index("trade_date")["close"] if not b_df.empty else pd.Series(dtype=float),
        etf_159915_open=open_px,
        etf_159915_prev_close=prev_px,
    )
    res["us_sources"] = sources
    res["checked_at"] = now.isoformat()
    res["review_only"] = (
        trade_date != now.date().isoformat()
        or not (9, 26) <= (now.hour, now.minute) < (9, 30)
        or os.environ.get("GITHUB_EVENT_NAME") != "schedule"
    )
    md = render_markdown(res)
    if res["review_only"]:
        md = "**历史回看或已过盘前窗口，仅供复核。**\n\n" + md
        print("::warning::C2 historical replay or delayed run. Review only.")
    if res["action"] in {"DATA_UNAVAILABLE", "PENDING_0925_OPEN"}:
        print("::error::C2 cannot confirm a decision with available data.")
    from short_alpha_admission.infrastructure.files import atomic_write_text, canonical_json_dumps
    print(canonical_json_dumps(res, indent=2, ensure_ascii=False, sanitize_non_finite=True))

    if args.output_json:
        atomic_write_text(Path(args.output_json), canonical_json_dumps(res, indent=2, ensure_ascii=False, sanitize_non_finite=True))
    if args.output_md:
        atomic_write_text(Path(args.output_md), md)
    summary_env = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if summary_env:
        with open(summary_env, "a", encoding="utf-8") as fh:
            fh.write(md)
    return 2 if res["action"] in {"DATA_UNAVAILABLE", "PENDING_0925_OPEN"} else 0


if __name__ == "__main__":
    raise SystemExit(main())
