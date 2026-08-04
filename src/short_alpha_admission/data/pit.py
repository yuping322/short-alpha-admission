from __future__ import annotations

import pandas as pd


def validate_known_at(signals: pd.DataFrame) -> pd.DataFrame:
    """Return signal-level PIT warnings without silently changing the board."""
    if signals.empty:
        return pd.DataFrame(columns=["strategy_id", "strategy_version", "signal_date", "stock_code", "rule_id", "severity", "message"])
    rows = []
    known = pd.to_datetime(signals["known_at"], errors="coerce", utc=True)
    decision = pd.to_datetime(signals.get("decision_at", signals["known_at"]), errors="coerce", utc=True)
    signal_date = pd.to_datetime(signals["signal_date"], errors="coerce", utc=True)
    for index in signals.index[known.isna() | decision.isna() | signal_date.isna()]:
        rows.append({**signals.loc[index, ["strategy_id", "strategy_version", "signal_date", "stock_code"]].to_dict(), "rule_id": "PIT_TIMESTAMP_MISSING", "severity": "ERROR", "message": "known_at/decision_at/signal_date is not parseable"})
    invalid = known.notna() & decision.notna() & (known > decision)
    for index in signals.index[invalid]:
        rows.append({**signals.loc[index, ["strategy_id", "strategy_version", "signal_date", "stock_code"]].to_dict(), "rule_id": "PIT_KNOWN_AFTER_DECISION", "severity": "ERROR", "message": "known_at is later than decision_at"})
    wrong_day = known.notna() & signal_date.notna() & (known.dt.date != signal_date.dt.date)
    for index in signals.index[wrong_day]:
        rows.append({**signals.loc[index, ["strategy_id", "strategy_version", "signal_date", "stock_code"]].to_dict(), "rule_id": "PIT_WRONG_SIGNAL_DAY", "severity": "ERROR", "message": "known_at is not on signal date"})
    return pd.DataFrame(rows)
