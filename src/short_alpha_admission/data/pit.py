from __future__ import annotations

import pandas as pd


def validate_known_at(signals: pd.DataFrame) -> pd.DataFrame:
    """Return signal-level PIT warnings without silently changing the board."""
    if signals.empty:
        return pd.DataFrame(columns=["strategy_id", "strategy_version", "signal_date", "stock_code", "rule_id", "severity", "message"])
    rows = []
    known = pd.to_datetime(signals["known_at"], errors="coerce", utc=True)
    signal_date = pd.to_datetime(signals["signal_date"], errors="coerce")
    if "decision_at" in signals.columns:
        decision = pd.to_datetime(signals["decision_at"], errors="coerce", utc=True)
    else:
        eod_local = (
            signal_date.dt.normalize() + pd.Timedelta(hours=23, minutes=59, seconds=59)
        ).dt.tz_localize("Asia/Shanghai", nonexistent="shift_forward", ambiguous="NaT")
        decision = eod_local.dt.tz_convert("UTC")
    for index in signals.index[known.isna() | decision.isna() | signal_date.isna()]:
        rows.append({**signals.loc[index, ["strategy_id", "strategy_version", "signal_date", "stock_code"]].to_dict(), "rule_id": "PIT_TIMESTAMP_MISSING", "severity": "ERROR", "message": "known_at/decision_at/signal_date is not parseable"})
    invalid = known.notna() & decision.notna() & (known > decision)
    for index in signals.index[invalid]:
        rows.append({**signals.loc[index, ["strategy_id", "strategy_version", "signal_date", "stock_code"]].to_dict(), "rule_id": "PIT_KNOWN_AFTER_DECISION", "severity": "ERROR", "message": "known_at is later than decision_at"})
    known_local_date = known.dt.tz_convert("Asia/Shanghai").dt.date
    wrong_day = known.notna() & signal_date.notna() & (known_local_date != signal_date.dt.date)
    for index in signals.index[wrong_day]:
        rows.append({**signals.loc[index, ["strategy_id", "strategy_version", "signal_date", "stock_code"]].to_dict(), "rule_id": "PIT_WRONG_SIGNAL_DAY", "severity": "ERROR", "message": "known_at is not on signal date"})
    for ann_col in ("source_ann_date", "pub_date"):
        if ann_col in signals.columns:
            ann_dt = pd.to_datetime(signals[ann_col], errors="coerce")
            future_src = ann_dt.notna() & signal_date.notna() & (ann_dt.dt.normalize() > signal_date.dt.normalize())
            for index in signals.index[future_src]:
                rows.append({**signals.loc[index, ["strategy_id", "strategy_version", "signal_date", "stock_code"]].to_dict(), "rule_id": "PIT_SOURCE_AFTER_SIGNAL_DATE", "severity": "ERROR", "message": f"{ann_col} is later than signal_date"})
    return pd.DataFrame(rows)

SEASONAL_EVENT_MONTHS: frozenset[int] = frozenset({1, 4, 7, 8, 10})


def board_price_limit(stock_code: str, trade_date: str | pd.Timestamp) -> float:
    """Return statutory A-share daily price limit (0.10, 0.20, or 0.30)."""
    raw = str(stock_code).strip().lower()
    code = raw.split(".")[-1] if "." in raw else raw
    code = code.zfill(6)
    if code.startswith(("4", "8", "92")):
        return 0.30
    if code.startswith("688"):
        return 0.20
    if code.startswith(("300", "301")) and pd.Timestamp(trade_date) >= pd.Timestamp("2020-08-24"):
        return 0.20
    return 0.10


def validate_pit_ann_date(
    ann_date: str | pd.Timestamp,
    end_date: str | pd.Timestamp | None = None,
    *,
    max_lag_days: int = 180,
) -> bool:
    """Validate PIT announcement date against statutory filing windows.

    Guards against missing/unparseable dates, look-ahead (``ann_date < end_date``),
    and retroactive vendor overwrites where ``ann_date`` is shifted far past
    the statutory filing window for ``end_date``.
    """
    ann = pd.to_datetime(ann_date, errors="coerce")
    if pd.isna(ann):
        return False
    if end_date is None or pd.isna(pd.to_datetime(end_date, errors="coerce")):
        return True
    end = pd.to_datetime(end_date, errors="coerce")
    lag_days = int((ann.normalize() - end.normalize()).days)
    if lag_days < 0:
        return False
    if lag_days > int(max_lag_days):
        return False
    return True


def compute_unbuyable_t1_flag(
    bars: pd.DataFrame,
    *,
    stock_col: str = "stock_code",
    date_col: str = "trade_date",
    open_col: str = "open",
    high_col: str = "high",
    low_col: str = "low",
    prev_close_col: str = "pre_close",
    volume_col: str = "volume",
    near_limit_ratio: float = 0.95,
    one_word_tol: float = 1e-6,
) -> pd.Series:
    """Flag T+1 bars that cannot realistically be bought (one-word limit-up, near-limit open, suspended)."""
    if bars is None or bars.empty:
        return pd.Series(dtype=bool)
    op = pd.to_numeric(bars[open_col], errors="coerce")
    hi = pd.to_numeric(bars[high_col], errors="coerce") if high_col in bars.columns else op
    lo = pd.to_numeric(bars[low_col], errors="coerce") if low_col in bars.columns else op
    prev = pd.to_numeric(bars[prev_close_col], errors="coerce") if prev_close_col in bars.columns else pd.Series(float("nan"), index=bars.index)
    vol = pd.to_numeric(bars[volume_col], errors="coerce") if volume_col in bars.columns else pd.Series(1.0, index=bars.index)

    limits = pd.Series(
        [
            board_price_limit(sc, td)
            for sc, td in zip(bars[stock_col], bars[date_col])
        ],
        index=bars.index,
        dtype=float,
    )
    open_ret = (op / prev) - 1.0
    suspended = vol.isna() | (vol <= 0) | op.isna() | (op <= 0)
    near_limit_open = prev.notna() & (prev > 0) & (open_ret >= limits * float(near_limit_ratio))
    one_word_limit = (
        prev.notna()
        & (prev > 0)
        & ((hi - lo).abs() <= one_word_tol * op.abs().clip(lower=1.0))
        & (open_ret >= limits * 0.90)
    )
    return (suspended | near_limit_open | one_word_limit).astype(bool)


def align_pit_event_to_trade_date(
    events: pd.DataFrame,
    trade_dates: pd.Series | list[pd.Timestamp] | pd.DatetimeIndex,
    *,
    ann_date_col: str = "ann_date",
    end_date_col: str | None = "end_date",
    max_lag_days: int = 180,
    enforce_statutory_window: bool = True,
) -> pd.DataFrame:
    """Map each verified PIT event to reaction bar ``T = first_trade_date >= ann_date``."""
    if events is None or events.empty:
        out = pd.DataFrame(columns=list(events.columns) + ["reaction_trade_date"]) if events is not None else pd.DataFrame(columns=["reaction_trade_date"])
        return out
    td_index = pd.DatetimeIndex(sorted(pd.to_datetime(trade_dates).normalize().unique()))
    if len(td_index) == 0:
        return events.iloc[0:0].assign(reaction_trade_date=pd.NaT)

    df = events.copy()
    ann_series = pd.to_datetime(df[ann_date_col], errors="coerce").dt.normalize()
    if enforce_statutory_window:
        if end_date_col and end_date_col in df.columns:
            valid_mask = pd.Series(
                [
                    validate_pit_ann_date(a, e, max_lag_days=max_lag_days)
                    for a, e in zip(ann_series, df[end_date_col])
                ],
                index=df.index,
            )
        else:
            valid_mask = ann_series.notna()
        df = df.loc[valid_mask].copy()
        ann_series = ann_series.loc[valid_mask]

    if df.empty:
        return df.assign(reaction_trade_date=pd.NaT)

    positions = td_index.searchsorted(ann_series.values, side="left")
    in_bounds = positions < len(td_index)
    df = df.loc[in_bounds].copy()
    df["reaction_trade_date"] = td_index[positions[in_bounds]]
    return df.reset_index(drop=True)
