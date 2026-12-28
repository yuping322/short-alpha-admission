"""Pluggable Point-in-Time Fundamental Forensics Pre-Trade Gate for SAA.

Ported natively from qsearch's Forensics v2.3 contract with zero external
dependencies. Enforces strict ``ann_date < asof_date`` PIT filtering and maps
``PASS`` / ``WATCH`` / ``REDUCE`` / ``VETO`` actions onto signal weights.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from short_alpha_admission.infrastructure.dates import normalize_trade_date_series

GATE_ACTION_TO_CODE: dict[str, int] = {
    "PASS": 0,
    "WATCH": 1,
    "REDUCE": 2,
    "VETO": 3,
}

CODE_TO_GATE_ACTION: dict[int, str] = {v: k for k, v in GATE_ACTION_TO_CODE.items()}


def encode_gate_action(gate_action: str | None) -> int:
    """Encode Forensics gate string into ordinal integer (0=PASS .. 3=VETO).

    Fail-closed on unrecognized non-empty action strings to prevent silent PASS.
    """
    if gate_action is None or (isinstance(gate_action, float) and np.isnan(gate_action)):
        return 0
    norm = str(gate_action).strip().upper()
    if not norm:
        return 0
    if norm not in GATE_ACTION_TO_CODE:
        raise ValueError(f"Unknown forensics gate action: {gate_action!r}")
    return GATE_ACTION_TO_CODE[norm]


def filter_pit_forensics(
    forensics_df: pd.DataFrame | None,
    asof_date: str | pd.Timestamp,
    *,
    stock_col: str = "stock_code",
    ann_date_col: str = "ann_date",
) -> pd.DataFrame:
    """Keep strictly Point-in-Time records with ``ann_date < asof_date`` (latest per stock)."""
    if forensics_df is None or forensics_df.empty:
        return pd.DataFrame(columns=[stock_col, ann_date_col, "gate_action"])
    out = forensics_df.copy()
    if ann_date_col not in out.columns:
        return out.iloc[0:0].copy()
    asof_ts = pd.Timestamp(asof_date).normalize()
    ann_ts = pd.to_datetime(out[ann_date_col], errors="coerce").dt.normalize()
    valid = ann_ts.notna() & (ann_ts < asof_ts)
    out = out.loc[valid].copy()
    if out.empty:
        return out
    out["_pit_ann_ts"] = ann_ts.loc[valid]
    if stock_col in out.columns:
        out = (
            out.sort_values([stock_col, "_pit_ann_ts"], ascending=[True, True])
            .drop_duplicates(subset=[stock_col], keep="last")
        )
    return out.drop(columns=["_pit_ann_ts"]).reset_index(drop=True)


def apply_forensics_gate(
    signals: pd.DataFrame,
    forensics_df: pd.DataFrame | None,
    *,
    asof_date: str | pd.Timestamp | None = None,
    stock_col: str = "stock_code",
    date_col: str = "signal_date",
    ann_date_col: str = "ann_date",
    action_col: str = "gate_action",
    weight_col: str = "weight",
    reduce_multiplier: float = 0.5,
    drop_veto: bool = True,
    renorm_weights: bool = False,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Apply PIT Forensics gate (PASS/WATCH/REDUCE/VETO) to a SAA signals frame.

    When ``asof_date`` is omitted and ``date_col`` exists on ``signals``, PIT
    filtering is applied per signal date strictly enforcing ``ann_date < signal_date``.
    """
    if not math.isfinite(float(reduce_multiplier)) or float(reduce_multiplier) < 0.0:
        raise ValueError(f"reduce_multiplier must be finite and non-negative, got {reduce_multiplier!r}")
    if signals is None or signals.empty:
        empty_summary = {
            "input_count": 0,
            "output_count": 0,
            "vetoed_count": 0,
            "reduced_count": 0,
            "watch_count": 0,
            "pass_count": 0,
        }
        return (pd.DataFrame() if signals is None else signals.copy()), empty_summary

    out = signals.copy()
    out["forensics_gate_action"] = "PASS"
    out["forensics_gate_code"] = 0

    if forensics_df is not None and not forensics_df.empty and stock_col in out.columns and stock_col in forensics_df.columns:
        def _normalize_action(raw_val: object) -> str:
            code_num = encode_gate_action(None if pd.isna(raw_val) else str(raw_val))
            return CODE_TO_GATE_ACTION[code_num]

        if asof_date is not None:
            pit = filter_pit_forensics(forensics_df, asof_date, stock_col=stock_col, ann_date_col=ann_date_col)
            if not pit.empty and action_col in pit.columns:
                action_map = {
                    str(code): _normalize_action(act)
                    for code, act in zip(pit[stock_col], pit[action_col])
                }
                mapped = out[stock_col].astype(str).map(action_map).fillna("PASS")
                out["forensics_gate_action"] = mapped
                out["forensics_gate_code"] = mapped.map(encode_gate_action).astype(int)
        elif date_col in out.columns and action_col in forensics_df.columns and ann_date_col in forensics_df.columns:
            sig_dates = normalize_trade_date_series(out[date_col])
            valid_mask = sig_dates.notna().to_numpy()
            fwork = forensics_df[[stock_col, ann_date_col, action_col]].copy()
            fwork[stock_col] = fwork[stock_col].astype(str)
            fwork["_ann_dt"] = normalize_trade_date_series(fwork[ann_date_col])
            fwork = fwork.dropna(subset=["_ann_dt"]).sort_values(["_ann_dt", stock_col], kind="mergesort")
            fwork = fwork.drop_duplicates(subset=[stock_col, "_ann_dt"], keep="last")
            if valid_mask.any() and not fwork.empty:
                pos_idx = np.flatnonzero(valid_mask)
                left = pd.DataFrame({
                    "_pos": pos_idx,
                    stock_col: out[stock_col].astype(str).to_numpy()[pos_idx],
                    "_sig_dt": sig_dates.to_numpy()[pos_idx],
                }).sort_values(["_sig_dt", stock_col], kind="mergesort")
                merged = pd.merge_asof(
                    left,
                    fwork[[stock_col, "_ann_dt", action_col]],
                    left_on="_sig_dt",
                    right_on="_ann_dt",
                    by=stock_col,
                    direction="backward",
                    allow_exact_matches=False,
                )
                mapped = merged[action_col].fillna("PASS").astype(str).str.upper()
                actions_arr = out["forensics_gate_action"].to_numpy(dtype=object, copy=True)
                codes_arr = out["forensics_gate_code"].to_numpy(dtype=int, copy=True)
                target_pos = merged["_pos"].to_numpy(dtype=int)
                actions_arr[target_pos] = mapped.to_numpy()
                codes_arr[target_pos] = mapped.map(encode_gate_action).astype(int).to_numpy()
                out["forensics_gate_action"] = actions_arr
                out["forensics_gate_code"] = codes_arr

    veto_mask = out["forensics_gate_code"].eq(GATE_ACTION_TO_CODE["VETO"])
    reduce_mask = out["forensics_gate_code"].eq(GATE_ACTION_TO_CODE["REDUCE"])
    watch_mask = out["forensics_gate_code"].eq(GATE_ACTION_TO_CODE["WATCH"])
    pass_mask = out["forensics_gate_code"].eq(GATE_ACTION_TO_CODE["PASS"])

    input_count = int(len(out))
    vetoed_count = int(veto_mask.sum())
    reduced_count = int(reduce_mask.sum())
    watch_count = int(watch_mask.sum())
    pass_count = int(pass_mask.sum())

    if weight_col in out.columns:
        w_num = pd.to_numeric(out[weight_col], errors="coerce")
        out[weight_col] = w_num.where(np.isfinite(w_num), 0.0)
        if reduce_mask.any():
            out.loc[reduce_mask, weight_col] = out.loc[reduce_mask, weight_col] * float(reduce_multiplier)
        if not drop_veto and veto_mask.any():
            out.loc[veto_mask, weight_col] = 0.0

    if drop_veto:
        out = out.loc[~veto_mask].copy()

    if renorm_weights and weight_col in out.columns and not out.empty:
        if date_col in out.columns:
            group_cols = [c for c in ("strategy_id", date_col) if c in out.columns]
            sums = out.groupby(group_cols)[weight_col].transform("sum")
            pos = sums > 0
            out.loc[pos, weight_col] = out.loc[pos, weight_col] / sums.loc[pos]
        else:
            total = float(out[weight_col].sum())
            if total > 0:
                out[weight_col] = out[weight_col] / total

    summary = {
        "input_count": input_count,
        "output_count": int(len(out)),
        "vetoed_count": vetoed_count,
        "reduced_count": reduced_count,
        "watch_count": watch_count,
        "pass_count": pass_count,
    }
    return out.reset_index(drop=True), summary


__all__ = [
    "CODE_TO_GATE_ACTION",
    "GATE_ACTION_TO_CODE",
    "apply_forensics_gate",
    "encode_gate_action",
    "filter_pit_forensics",
]
