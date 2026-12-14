"""Anti-stampede risk guards for Track-C weekly small/micro-cap strategies.

Implements the three empirically validated guards from the 2025 strategy audit:
  A. Calendar cash guard (Rank #6 ``34_中小综指微盘Top5(1/4月空仓)``):
     zero exposure during earnings/annual-report audit months (January & April),
     plus idempotent first-trading-day re-entry on February / May open.
  B. Acute micro-cap selloff breaker (Rank #1 ``28_微盘一致性风控``):
     monitors the daily equal-weight return and down-stock ratio of the smallest
     ``bottom_n=20`` tradable CSI1000 stocks by ``circ_mv_cny``. When
     ``down_ratio >= 0.85`` AND ``mean_ret < -0.025``, halts new exposure for
     ``cooldown_days=5`` trading sessions (strictly causal at T close).
  C. CSI1000 20-day diffusion dual-EMA scaler (Rank #16 ``37_微盘股扩散指数双均线择时``):
     computes daily ``breadth20 = frac(close > ma20)`` across the universe;
     scales exposure to ``risk_off_scale=0.5`` when ``EMA(6) < EMA(28)``.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


DEFAULT_CASH_MONTHS = (1, 4)
DEFAULT_BREAKER_BOTTOM_N = 20
DEFAULT_BREAKER_DOWN_RATIO = 0.85
DEFAULT_BREAKER_MEAN_RET = -0.025
DEFAULT_BREAKER_COOLDOWN_DAYS = 5
DEFAULT_DIFFUSION_MA_WINDOW = 20
DEFAULT_DIFFUSION_EMA_FAST = 6
DEFAULT_DIFFUSION_EMA_SLOW = 28
DEFAULT_DIFFUSION_RISK_OFF_SCALE = 0.5


def calendar_cash_guard(
    dates: pd.DatetimeIndex | pd.Series,
    *,
    cash_months: tuple[int, ...] = DEFAULT_CASH_MONTHS,
) -> pd.Series:
    """Return boolean Series indexed by ``trade_date`` (True = cash/empty month)."""
    dt = pd.DatetimeIndex(pd.to_datetime(dates)).sort_values().unique()
    return pd.Series(dt.month.isin(cash_months), index=dt, name="is_cash_month", dtype=bool)


def is_post_cash_reentry_day(
    dates: pd.DatetimeIndex | pd.Series,
    *,
    cash_months: tuple[int, ...] = DEFAULT_CASH_MONTHS,
) -> pd.Series:
    """Return True on the first trading session immediately following a cash month (e.g. Feb/May)."""
    dt = pd.DatetimeIndex(pd.to_datetime(dates)).sort_values().unique()
    in_cash = pd.Series(dt.month.isin(cash_months), index=dt, dtype=bool)
    prev_in_cash = in_cash.shift(1, fill_value=False)
    reentry = (~in_cash) & prev_in_cash
    reentry.name = "is_post_cash_reentry"
    return reentry


def acute_selloff_breaker(
    panel: pd.DataFrame,
    *,
    bottom_n: int = DEFAULT_BREAKER_BOTTOM_N,
    down_ratio_thresh: float = DEFAULT_BREAKER_DOWN_RATIO,
    mean_ret_thresh: float = DEFAULT_BREAKER_MEAN_RET,
    cooldown_days: int = DEFAULT_BREAKER_COOLDOWN_DAYS,
) -> pd.DataFrame:
    """Compute strictly causal micro-cap acute selloff circuit breaker state per trade_date.

    Expects ``panel`` with ``stock_code``, ``trade_date``, ``close``, and ``circ_mv_cny``.
    Returns DataFrame indexed by ``trade_date`` with columns
    ``[down_ratio, mean_ret, trigger, is_halted]``.
    """
    if panel.empty:
        return pd.DataFrame(columns=["down_ratio", "mean_ret", "trigger", "is_halted"])

    work = panel[["stock_code", "trade_date", "close", "circ_mv_cny"]].copy()
    work["trade_date"] = pd.to_datetime(work["trade_date"], errors="coerce").astype("datetime64[ns]")
    work["close"] = pd.to_numeric(work["close"], errors="coerce")
    work["circ_mv_cny"] = pd.to_numeric(work["circ_mv_cny"], errors="coerce")
    work = work.sort_values(["stock_code", "trade_date"])
    work["ret1"] = work.groupby("stock_code", group_keys=False)["close"].pct_change(1, fill_method=None)

    rows: list[dict[str, object]] = []
    for day, grp in work.groupby("trade_date", sort=True):
        valid = grp.dropna(subset=["circ_mv_cny", "ret1"])
        valid = valid.loc[valid["circ_mv_cny"] > 0.0]
        if valid.empty:
            rows.append({"trade_date": day, "down_ratio": np.nan, "mean_ret": np.nan, "trigger": False})
            continue
        smallest = valid.nsmallest(int(bottom_n), "circ_mv_cny")
        down_ratio = float((smallest["ret1"] < 0.0).mean())
        mean_ret = float(smallest["ret1"].mean())
        trig = (down_ratio >= float(down_ratio_thresh)) and (mean_ret < float(mean_ret_thresh))
        rows.append({"trade_date": day, "down_ratio": down_ratio, "mean_ret": mean_ret, "trigger": trig})

    df = pd.DataFrame(rows).set_index("trade_date").sort_index()
    halted = np.zeros(len(df), dtype=bool)
    cooldown_left = 0
    for idx, trig in enumerate(df["trigger"].to_numpy(dtype=bool)):
        if trig:
            cooldown_left = max(1, int(cooldown_days))
        if cooldown_left > 0:
            halted[idx] = True
            cooldown_left -= 1
    df["is_halted"] = halted
    return df


def csi1000_diffusion_scaler(
    panel: pd.DataFrame,
    *,
    ma_window: int = DEFAULT_DIFFUSION_MA_WINDOW,
    ema_fast: int = DEFAULT_DIFFUSION_EMA_FAST,
    ema_slow: int = DEFAULT_DIFFUSION_EMA_SLOW,
    risk_off_scale: float = DEFAULT_DIFFUSION_RISK_OFF_SCALE,
) -> pd.DataFrame:
    """Compute strictly causal 20-day diffusion index & EMA(6)/EMA(28) exposure scaler."""
    if panel.empty:
        return pd.DataFrame(columns=["diffusion_20", "ema_fast", "ema_slow", "diffusion_scale"])

    work = panel[["stock_code", "trade_date", "close"]].copy()
    work["trade_date"] = pd.to_datetime(work["trade_date"], errors="coerce").astype("datetime64[ns]")
    work["close"] = pd.to_numeric(work["close"], errors="coerce")
    work = work.sort_values(["stock_code", "trade_date"])
    work["ma"] = (
        work.groupby("stock_code", group_keys=False)["close"]
        .transform(lambda s: s.rolling(int(ma_window), min_periods=max(5, int(ma_window) // 2)).mean())
    )
    valid = work.dropna(subset=["close", "ma"])
    if valid.empty:
        dates = pd.DatetimeIndex(work["trade_date"].dropna().unique()).sort_values()
        return pd.DataFrame(
            {"diffusion_20": np.nan, "ema_fast": np.nan, "ema_slow": np.nan, "diffusion_scale": 1.0},
            index=dates,
        )
    diff = (
        valid.assign(above=(valid["close"] > valid["ma"]).astype(float))
        .groupby("trade_date")["above"]
        .mean()
        .sort_index()
    )
    fast = diff.ewm(span=int(ema_fast), adjust=False, min_periods=int(ema_fast)).mean()
    slow = diff.ewm(span=int(ema_slow), adjust=False, min_periods=int(ema_slow)).mean()
    # Stay at 1.0 during warmup; scale down to risk_off_scale only when EMA_fast < EMA_slow.
    scale = pd.Series(1.0, index=diff.index, dtype=float)
    risk_off = fast.notna() & slow.notna() & (fast < slow)
    scale = scale.where(~risk_off, float(risk_off_scale))
    return pd.DataFrame(
        {"diffusion_20": diff, "ema_fast": fast, "ema_slow": slow, "diffusion_scale": scale},
        index=diff.index,
    )


def combine_micro_cap_guards(
    panel: pd.DataFrame,
    *,
    use_calendar_cash: bool = True,
    cash_months: tuple[int, ...] = DEFAULT_CASH_MONTHS,
    use_acute_breaker: bool = True,
    use_diffusion_scaler: bool = True,
    risk_off_scale: float = DEFAULT_DIFFUSION_RISK_OFF_SCALE,
) -> pd.DataFrame:
    """Combine calendar cash guard, acute selloff breaker, and diffusion scaler into daily exposure_scale."""
    dates = pd.DatetimeIndex(pd.to_datetime(panel["trade_date"], errors="coerce").dropna().unique()).sort_values()
    out = pd.DataFrame(index=dates)
    out.index.name = "trade_date"

    cash = calendar_cash_guard(dates, cash_months=cash_months) if use_calendar_cash else pd.Series(False, index=dates)
    reentry = is_post_cash_reentry_day(dates, cash_months=cash_months) if use_calendar_cash else pd.Series(False, index=dates)
    out["is_cash_month"] = cash.reindex(dates, fill_value=False)
    out["is_post_cash_reentry"] = reentry.reindex(dates, fill_value=False)

    if use_acute_breaker and "circ_mv_cny" in panel.columns:
        brk = acute_selloff_breaker(panel).reindex(dates)
        out["breaker_halted"] = brk["is_halted"].fillna(False).astype(bool)
    else:
        out["breaker_halted"] = False

    if use_diffusion_scaler:
        diff = csi1000_diffusion_scaler(panel, risk_off_scale=risk_off_scale).reindex(dates)
        out["diffusion_scale"] = diff["diffusion_scale"].fillna(1.0).astype(float)
    else:
        out["diffusion_scale"] = 1.0

    scale = out["diffusion_scale"].copy()
    scale = scale.where(~out["breaker_halted"], 0.0)
    scale = scale.where(~out["is_cash_month"], 0.0)
    out["exposure_scale"] = scale.clip(lower=0.0, upper=1.0)
    return out
