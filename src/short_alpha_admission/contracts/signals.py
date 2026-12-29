from __future__ import annotations

import numpy as np
import pandas as pd

from short_alpha_admission.infrastructure.dates import SHANGHAI_TZ, normalize_trade_date_series

SIGNAL_COLUMNS = [
    "run_id", "schema_version", "strategy_id", "strategy_version", "signal_date", "stock_code", "signal_instance",
    "side", "signal_type", "score_raw", "score", "rank_pct", "target_weight",
    "hold_days", "entry_model", "known_at", "decision_at", "source_quality", "source_artifact",
    "source_fingerprint", "beta_tag", "alpha_tag", "capacity_tag", "defect_tags",
]
FORBIDDEN_SIGNAL_COLUMNS = {
    "fwd_ret", "fwd_ret_1d", "fwd_ret_3d", "fwd_ret_5d", "fwd_ret_10d", "future_return",
}


def normalise_signals(df: pd.DataFrame, strategy_id: str, version: str, hold_days: int,
                      signal_type: str, source_quality: str, source_artifact: str,
                      entry_model: str = "next_open") -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=SIGNAL_COLUMNS)
    out = df.copy()
    out["signal_date"] = pd.to_datetime(out["signal_date"], errors="coerce")
    out["stock_code"] = out["stock_code"].astype(str)
    out["run_id"] = out.get("run_id", "unassigned")
    out["schema_version"] = out.get("schema_version", "signal_board/1.1")
    out["strategy_id"] = strategy_id
    out["strategy_version"] = version
    out["signal_instance"] = out.get("signal_instance", "close")
    out["side"] = out.get("side", "long")
    out["signal_type"] = signal_type
    out["hold_days"] = hold_days
    out["entry_model"] = entry_model
    raw_known_at = out.get("known_at")
    known_tokens = {"T_close", "T_after_close", "T_after_close_assumed_lhb"}
    if raw_known_at is None or (isinstance(raw_known_at, pd.Series) and raw_known_at.astype(str).isin(known_tokens).all()):
        out["known_at"] = (
            pd.to_datetime(out["signal_date"], errors="coerce")
            .dt.tz_localize("Asia/Shanghai")
            + pd.Timedelta(hours=16)
        )
    else:
        parsed = pd.to_datetime(raw_known_at, errors="coerce", utc=True)
        out["known_at"] = parsed.dt.tz_convert("Asia/Shanghai")
    out["decision_at"] = out.get("decision_at", out["known_at"])
    out["source_fingerprint"] = out.get("source_fingerprint", "unknown")
    out["source_quality"] = source_quality
    out["source_artifact"] = source_artifact
    out["target_weight"] = out.get("target_weight", 1.0)
    counts = out.groupby("signal_date")["stock_code"].transform("count").replace(0, 1)
    if out["target_weight"].isna().all() or (out["target_weight"] == 1).all():
        out["target_weight"] = 1.0 / counts
    for col, value in [("score_raw", 0.0), ("score", 0.0), ("rank_pct", 0.0),
                       ("beta_tag", ""), ("alpha_tag", ""), ("capacity_tag", "small"),
                       ("defect_tags", "")]:
        if col not in out:
            out[col] = value
    extra_cols = [c for c in out.columns if c not in SIGNAL_COLUMNS and c not in FORBIDDEN_SIGNAL_COLUMNS]
    out = out[SIGNAL_COLUMNS + extra_cols].dropna(subset=["signal_date", "stock_code"])
    dup = out.duplicated(["strategy_id", "strategy_version", "signal_date", "stock_code", "signal_instance"])
    if dup.any():
        raise ValueError(f"duplicate signals: {int(dup.sum())}")
    return out


def validate_signals(df: pd.DataFrame) -> None:
    missing = [c for c in SIGNAL_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"missing signal columns: {missing}")
    leaked = sorted(FORBIDDEN_SIGNAL_COLUMNS.intersection(df.columns))
    if leaked:
        raise ValueError(f"future-return columns are forbidden in signal board: {leaked}")
    known_at = pd.to_datetime(df["known_at"], errors="coerce", utc=True)
    decision_at = pd.to_datetime(df["decision_at"], errors="coerce", utc=True)
    signal_dates = normalize_trade_date_series(df["signal_date"])
    if signal_dates.isna().any():
        raise ValueError("signal_date is required for every signal")
    if known_at.isna().any():
        raise ValueError("known_at is required for every signal")
    if decision_at.isna().any():
        raise ValueError("decision_at is required for every signal")
    if (known_at > decision_at).any():
        raise ValueError("known_at cannot be later than decision_at")
    if (known_at.dt.tz_convert(SHANGHAI_TZ).dt.date != signal_dates.dt.date).any():
        raise ValueError("known_at must be on the signal date")
    if (decision_at.dt.tz_convert(SHANGHAI_TZ).dt.date != signal_dates.dt.date).any():
        raise ValueError("decision_at must be on the signal date")
    side = df["side"].astype(str).str.lower()
    if not side.isin({"long", "flat"}).all():
        raise ValueError("side must be long or flat")
    if not df["entry_model"].astype(str).isin({"next_open", "next_vwap", "next_close"}).all():
        raise ValueError("unsupported entry_model")
    holds = pd.to_numeric(df["hold_days"], errors="coerce")
    weights = pd.to_numeric(df["target_weight"], errors="coerce")
    if (
        not np.isfinite(holds).all()
        or not np.isfinite(weights).all()
        or (holds <= 0).any()
        or (holds % 1 != 0).any()
        or (weights < 0).any()
        or (weights > 1).any()
    ):
        raise ValueError("invalid hold_days or target_weight")
    for column in (
        "run_id", "schema_version", "strategy_id", "strategy_version", "stock_code",
        "signal_instance", "signal_type", "source_quality", "source_artifact",
    ):
        if df[column].isna().any() or df[column].astype(str).str.strip().eq("").any():
            raise ValueError(f"{column} is required for every signal")
    if not df["schema_version"].astype(str).str.startswith("signal_board/").all():
        raise ValueError("schema_version must start with signal_board/")
    dup = df.duplicated(["strategy_id", "strategy_version", "signal_date", "stock_code", "signal_instance"])
    if dup.any():
        raise ValueError(f"duplicate signals: {int(dup.sum())}")
    sums = weights.groupby(
        [df["strategy_id"], df["strategy_version"], df["signal_date"], df["signal_instance"]],
    ).sum()
    if (sums > 1.000001).any():
        raise ValueError("daily target weights exceed one")
