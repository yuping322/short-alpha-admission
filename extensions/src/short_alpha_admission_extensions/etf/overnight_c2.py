"""Cross-timezone US overnight panic -> ChiNext 159915 1-day MR (``etf_us_overnight_panic_c2_v1``)
plus reusable Trend-Gated MA60 Bond/Cash Park (``select_trend_ma60_cash_park``).

Strictly causal signal timing (zero forward lookahead):
  - On A-share trading day ``T`` (pre-open, 09:25 CST call auction), observe the
    most recent US market close strictly before ``T`` (typically ``T-1`` US
    Eastern close, max staleness 5 calendar days; fail-closed if stale/missing).
  - Trigger: ``SPY_ret1 <= -2.0%`` OR ``VIX_ret1 >= +15.0%``.
  - Causal 09:25 auction gap-up guard (``max_open_gap = +1.0%``): if ``opens``
    is provided, require ``open_T / close_{T-1} - 1 <= max_open_gap`` so a
    post-holiday limit-up/gap-up open (e.g. 2024-10-08 +20% open) is never
    chased by a panic dip-buy strategy.
  - Execution: buy ``159915.SZ`` at ``T`` open, hold ``1`` session, exit at
    ``T+1`` open (or revert to idle-cash park).
  - Idle-cash park (``Trend-Gated MA60``): hold ``511260.SH`` when
    ``close(511260.SH) >= MA60(511260.SH)`` at ``T-1`` close, else switch to
    ``511360.SH`` short-duration reserve to hedge bond-bear drawdowns.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

CASH = "CASH"

STRATEGY_ID = "etf_us_overnight_panic_c2_v1"
STRATEGY_VERSION = "v1"
TARGET_SCHEMA_VERSION = "saa_etf_target/1.0"

DEFAULT_TARGET_ETF = "159915.SZ"
DEFAULT_DURATION_ETF = "511260.SH"
DEFAULT_SHORT_BOND_ETF = "511360.SH"
DEFAULT_FALLBACK_PARKS = ("511010.SH", "511880.SH")
DEFAULT_SPY_THRESH = -0.02
DEFAULT_VIX_THRESH = 0.15
DEFAULT_MAX_OPEN_GAP = 0.01
DEFAULT_HOLD_DAYS = 1
DEFAULT_MA_WINDOW = 60
DEFAULT_MAX_US_STALE_DAYS = 5


@dataclass(frozen=True)
class OvernightC2Signals:
    spy_ret1: pd.Series
    vix_ret1: pd.Series
    trigger_mask: pd.Series
    us_date_aligned: pd.Series


def select_trend_ma60_cash_park(
    sig_date: pd.Timestamp,
    closes: pd.DataFrame,
    *,
    duration_etf: str = DEFAULT_DURATION_ETF,
    short_bond_etf: str = DEFAULT_SHORT_BOND_ETF,
    fallback_parks: tuple[str, ...] = DEFAULT_FALLBACK_PARKS,
    ma_window: int = DEFAULT_MA_WINDOW,
) -> str:
    """Strictly causal Trend-Gated MA60 bond-park selector evaluated at ``sig_date`` close."""
    if duration_etf in closes.columns:
        raw_hist = pd.to_numeric(closes.loc[:sig_date, duration_etf], errors="coerce")
        hist = raw_hist[np.isfinite(raw_hist) & (raw_hist > 0.0)]
        if len(hist) >= int(ma_window):
            last_px = float(hist.iloc[-1])
            ma_val = float(hist.iloc[-int(ma_window):].mean())
            if np.isfinite(last_px) and last_px > 0.0 and np.isfinite(ma_val) and last_px >= ma_val:
                return duration_etf
            if short_bond_etf in closes.columns and sig_date in closes.index:
                sb_px = closes.at[sig_date, short_bond_etf]
                if np.isfinite(sb_px) and sb_px > 0.0:
                    return short_bond_etf
        elif len(hist) > 0 and np.isfinite(float(hist.iloc[-1])) and float(hist.iloc[-1]) > 0.0:
            return duration_etf

    for code in (short_bond_etf, *fallback_parks):
        if code in closes.columns and sig_date in closes.index:
            px = closes.at[sig_date, code]
            if np.isfinite(px) and px > 0.0:
                return code
    return CASH


def compute_overnight_c2_signals(
    cn_dates: pd.DatetimeIndex,
    spy_close: pd.Series,
    vix_close: pd.Series,
    *,
    spy_thresh: float = DEFAULT_SPY_THRESH,
    vix_thresh: float = DEFAULT_VIX_THRESH,
    max_stale_days: int = DEFAULT_MAX_US_STALE_DAYS,
) -> OvernightC2Signals:
    """Align T-1 US close (SPY & VIX) strictly before each A-share effective date ``T``."""
    cal = pd.DatetimeIndex(pd.to_datetime(cn_dates)).sort_values().unique()
    spy = pd.Series(spy_close, dtype=float).dropna().sort_index()
    spy = spy[np.isfinite(spy) & (spy > 0.0)]
    spy.index = pd.DatetimeIndex(pd.to_datetime(spy.index)).normalize()
    spy = spy[~spy.index.duplicated(keep="last")]

    vix = pd.Series(vix_close, dtype=float).dropna().sort_index()
    vix = vix[np.isfinite(vix) & (vix > 0.0)]
    vix.index = pd.DatetimeIndex(pd.to_datetime(vix.index)).normalize()
    vix = vix[~vix.index.duplicated(keep="last")]

    us = pd.DataFrame({
        "spy_ret1": spy.pct_change(fill_method=None).replace([np.inf, -np.inf], np.nan),
        "vix_ret1": vix.pct_change(fill_method=None).replace([np.inf, -np.inf], np.nan),
    }).dropna(how="all")
    us = us.reset_index().rename(columns={us.index.name or "index": "us_date"})
    us["us_date"] = pd.to_datetime(us["us_date"])

    left = pd.DataFrame({"eff_date": cal})
    aligned = pd.merge_asof(
        left.sort_values("eff_date"),
        us.sort_values("us_date"),
        left_on="eff_date",
        right_on="us_date",
        direction="backward",
        allow_exact_matches=False,
    ).set_index("eff_date")

    stale_days = (aligned.index - aligned["us_date"]).dt.days
    fresh = stale_days.le(int(max_stale_days)).fillna(False)

    spy_r = aligned["spy_ret1"].where(fresh)
    vix_r = aligned["vix_ret1"].where(fresh)
    trig = (spy_r.le(float(spy_thresh)) | vix_r.ge(float(vix_thresh))).fillna(False)

    return OvernightC2Signals(
        spy_ret1=spy_r,
        vix_ret1=vix_r,
        trigger_mask=trig,
        us_date_aligned=aligned["us_date"],
    )


def build_overnight_c2_targets(
    closes: pd.DataFrame,
    spy_close: pd.Series,
    vix_close: pd.Series,
    *,
    opens: pd.DataFrame | None = None,
    start: str | pd.Timestamp | None = None,
    end: str | pd.Timestamp | None = None,
    target_etf: str = DEFAULT_TARGET_ETF,
    spy_thresh: float = DEFAULT_SPY_THRESH,
    vix_thresh: float = DEFAULT_VIX_THRESH,
    max_open_gap: float | None = DEFAULT_MAX_OPEN_GAP,
    cash_park_mode: str = "trend_ma60",
    duration_etf: str = DEFAULT_DURATION_ETF,
    short_bond_etf: str = DEFAULT_SHORT_BOND_ETF,
    static_park_code: str = "511010.SH",
    ma_window: int = DEFAULT_MA_WINDOW,
    include_live_tail: bool = False,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Generate ``saa_etf_target/1.0`` target rows & diagnostics for ``C2_159915``."""
    c = closes.sort_index().astype(float)
    o = opens.reindex(c.index).astype(float) if opens is not None else None
    dates = c.index
    if len(dates) < 2:
        return pd.DataFrame(), pd.DataFrame()

    eff_dates = list(dates[1:])
    if include_live_tail:
        eff_dates.append(dates[-1] + pd.tseries.offsets.BDay(1))
    eff_index = pd.DatetimeIndex(eff_dates)

    signals = compute_overnight_c2_signals(
        eff_index,
        spy_close,
        vix_close,
        spy_thresh=spy_thresh,
        vix_thresh=vix_thresh,
    )

    start_ts = pd.Timestamp(start) if start is not None else dates[0]
    end_ts = pd.Timestamp(end) if end is not None else (dates[-1] if include_live_tail else dates[-2])

    target_rows: list[dict[str, object]] = []
    diag_rows: list[dict[str, object]] = []

    loop_end = len(dates) if include_live_tail else (len(dates) - 1)
    for idx in range(loop_end):
        sig_date = dates[idx]
        eff_date = dates[idx + 1] if (idx + 1) < len(dates) else (sig_date + pd.tseries.offsets.BDay(1))
        if sig_date < start_ts or sig_date > end_ts:
            continue

        raw_trig = bool(signals.trigger_mask.at[eff_date]) and (target_etf in c.columns)
        gap_blocked = False
        open_gap = np.nan
        if raw_trig and max_open_gap is not None and o is not None and target_etf in o.columns and eff_date in o.index:
            op_px = float(o.at[eff_date, target_etf])
            prev_cl = float(c.at[sig_date, target_etf])
            if np.isfinite(op_px) and np.isfinite(prev_cl) and prev_cl > 0.0:
                open_gap = op_px / prev_cl - 1.0
                if open_gap > float(max_open_gap):
                    gap_blocked = True

        triggered = raw_trig and (not gap_blocked)
        if triggered:
            target_rows.append({
                "signal_date": sig_date,
                "effective_date": eff_date,
                "security_code": target_etf,
                "target_weight": 1.0,
                "strategy_id": STRATEGY_ID,
                "schema_version": TARGET_SCHEMA_VERSION,
                "role": "offensive_overnight_c2",
                "hold_remaining": DEFAULT_HOLD_DAYS,
            })
            park_code = ""
        else:
            if cash_park_mode == "trend_ma60":
                park_code = select_trend_ma60_cash_park(
                    sig_date,
                    c,
                    duration_etf=duration_etf,
                    short_bond_etf=short_bond_etf,
                    ma_window=ma_window,
                )
            else:
                park_code = (
                    static_park_code
                    if (
                        static_park_code in c.columns
                        and np.isfinite(c.at[sig_date, static_park_code])
                        and float(c.at[sig_date, static_park_code]) > 0.0
                    )
                    else CASH
                )
            target_rows.append({
                "signal_date": sig_date,
                "effective_date": eff_date,
                "security_code": park_code,
                "target_weight": 1.0,
                "strategy_id": STRATEGY_ID,
                "schema_version": TARGET_SCHEMA_VERSION,
                "role": "cash_park",
                "hold_remaining": 1,
            })

        spy_val = signals.spy_ret1.at[eff_date]
        vix_val = signals.vix_ret1.at[eff_date]
        diag_rows.append({
            "trade_date": sig_date,
            "effective_date": eff_date,
            "us_date": signals.us_date_aligned.at[eff_date],
            "spy_ret1": float(spy_val) if np.isfinite(spy_val) else np.nan,
            "vix_ret1": float(vix_val) if np.isfinite(vix_val) else np.nan,
            "open_gap": float(open_gap) if np.isfinite(open_gap) else np.nan,
            "gap_blocked": gap_blocked,
            "triggered": triggered,
            "active_weight": 1.0 if triggered else 0.0,
            "idle_weight": 0.0 if triggered else 1.0,
            "cash_park_code": park_code,
            "strategy_id": STRATEGY_ID,
            "strategy_version": STRATEGY_VERSION,
        })

    return pd.DataFrame(target_rows), pd.DataFrame(diag_rows)
