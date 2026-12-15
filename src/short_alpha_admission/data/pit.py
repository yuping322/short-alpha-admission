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
