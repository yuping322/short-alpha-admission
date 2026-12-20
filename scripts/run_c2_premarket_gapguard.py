#!/usr/bin/env python3
"""Pre-market 09:26 CST lightweight decision trigger for ``etf_us_overnight_panic_c2_v1``.

Runs before A-share continuous auction (09:26 Asia/Shanghai) for orthogonal hybrid profiles
(``live_ortho_hybrid_v0141`` and ``live_ortho_hybrid_v0143``, both allocating 20% to C2):
1. Checks latest US close strictly prior to today (SPY daily return <= -2.0% OR VIX daily return >= +15.0%).
2. If panic triggered, fetches ChiNext ETF (159915.SZ) 09:25 auction open price vs prior close:
   - open_gap <= +1.0% -> ``BUY_159915`` (hold 1 trading day, exit next close / next-day rebalance)
   - open_gap >  +1.0% -> ``SKIP_GAP_GUARD`` (stay in Trend-Gated MA60 bond park)
3. If no panic triggered (or skipped by GapGuard), evaluates 511260.SH close vs MA60:
   - close > MA60 -> ``PARK_511260`` (10Y Treasury ETF)
   - close <= MA60 -> ``PARK_511360`` (Short-term FinBond ETF)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "src", ROOT / "extensions" / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from short_alpha_admission.etf.overnight_c2 import (
    DEFAULT_MAX_OPEN_GAP,
    DEFAULT_SPY_THRESH,
    DEFAULT_VIX_THRESH,
)
from short_alpha_admission.etf.overnight_c2_data import UA, _fetch_yahoo_ohlc


def _fetch_realtime_159915_quote() -> dict[str, float] | None:
    """Fetch 09:25 auction open & prev_close for 159915.SZ via Tencent qt API (fast, no token)."""
    url = "https://qt.gtimg.cn/q=sz159915"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("gbk", errors="ignore")
        parts = raw.split("~")
        if len(parts) > 6:
            prev_close = float(parts[4])
            open_px = float(parts[5])
            last_px = float(parts[3])
            if prev_close > 0 and (open_px > 0 or last_px > 0):
                px = open_px if open_px > 0 else last_px
                return {"prev_close": prev_close, "open": px, "last": last_px, "source": "tencent_qt"}
    except Exception:
        return None
    return None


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

    spy_s = spy_series.dropna().sort_index()
    vix_s = vix_series.dropna().sort_index()
    spy_r = spy_s.pct_change().dropna()
    vix_r = vix_s.pct_change().dropna()

    spy_prev = spy_r.loc[spy_r.index < ts]
    vix_prev = vix_r.loc[vix_r.index < ts]

    us_date = str(spy_prev.index[-1].date()) if not spy_prev.empty else None
    spy_ret = float(spy_prev.iloc[-1]) if not spy_prev.empty else None
    vix_ret = float(vix_prev.iloc[-1]) if not vix_prev.empty else None

    panic_triggered = bool(
        (spy_ret is not None and spy_ret <= spy_thresh)
        or (vix_ret is not None and vix_ret >= vix_thresh)
    )

    b_s = bond_511260_close.dropna().sort_index()
    b_prev = b_s.loc[b_s.index < ts]
    ma60 = float(b_prev.tail(60).mean()) if len(b_prev) >= 20 else None
    last_511260 = float(b_prev.iloc[-1]) if not b_prev.empty else None
    park_etf = "511260.SH" if (last_511260 is not None and ma60 is not None and last_511260 > ma60) else "511360.SH"
    park_action = "PARK_511260" if park_etf == "511260.SH" else "PARK_511360"

    open_gap: float | None = None
    if etf_159915_open is not None and etf_159915_prev_close is not None and etf_159915_prev_close > 0:
        open_gap = float(etf_159915_open / etf_159915_prev_close - 1.0)

    if not panic_triggered:
        action = park_action
        target_etf = park_etf
        reason = "US overnight calm (no panic trigger); hold Trend-Gated MA60 bond park."
    elif open_gap is None:
        action = "PENDING_0925_OPEN"
        target_etf = "159915.SZ"
        reason = "US overnight panic triggered; verify 159915.SZ 09:25 open gap <= +1.0% before buying."
    elif open_gap <= max_open_gap:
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
        f"- **Action**: `{res['action']}` -> Target ETF: **`{res['target_etf']}`** (20% sleeve for `v0.1.41-B` & `v0.1.43`)",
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

    trade_date = args.date.strip() or datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
    lookback_start = (pd.Timestamp(trade_date) - pd.Timedelta(days=140)).strftime("%Y-%m-%d")

    spy_df = _fetch_yahoo_ohlc("SPY", lookback_start, trade_date, tz_convert="America/New_York")
    vix_df = _fetch_yahoo_ohlc("^VIX", lookback_start, trade_date, tz_convert="America/New_York")
    b_df = _fetch_yahoo_ohlc("511260.SS", lookback_start, trade_date, tz_convert="Asia/Shanghai")

    rt = _fetch_realtime_159915_quote()
    open_px = rt["open"] if rt else None
    prev_px = rt["prev_close"] if rt else None
    if open_px is None or prev_px is None:
        e_df = _fetch_yahoo_ohlc("159915.SZ", lookback_start, trade_date, tz_convert="Asia/Shanghai")
        if len(e_df) >= 2:
            last_row = e_df.iloc[-1]
            if str(pd.Timestamp(last_row["trade_date"]).date()) == trade_date:
                open_px = float(last_row["open"]) if pd.notna(last_row["open"]) else None
                prev_px = float(e_df.iloc[-2]["close"])

    res = evaluate_c2_premarket(
        trade_date=trade_date,
        spy_series=spy_df.set_index("trade_date")["close"] if not spy_df.empty else pd.Series(dtype=float),
        vix_series=vix_df.set_index("trade_date")["close"] if not vix_df.empty else pd.Series(dtype=float),
        bond_511260_close=b_df.set_index("trade_date")["close"] if not b_df.empty else pd.Series(dtype=float),
        etf_159915_open=open_px,
        etf_159915_prev_close=prev_px,
    )
    md = render_markdown(res)
    print(json.dumps(res, indent=2, ensure_ascii=False))

    if args.output_json:
        p = Path(args.output_json)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.output_md:
        p = Path(args.output_md)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(md, encoding="utf-8")
    summary_env = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if summary_env:
        with open(summary_env, "a", encoding="utf-8") as fh:
            fh.write(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
