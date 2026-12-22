"""Strategy-level causal truncation and 0-seed determinism verification."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

import numpy as np
import pandas as pd

_DATE_COLUMNS = (
    "trade_date",
    "signal_date",
    "ann_date",
    "pub_date",
    "snapshot_date",
    "effective_date",
    "end_date",
    "date",
)


def _truncate_frame(frame: pd.DataFrame, cutoff: pd.Timestamp) -> pd.DataFrame:
    """Strictly drop any row with a date column later than ``cutoff``."""
    if frame is None or not isinstance(frame, pd.DataFrame) or frame.empty:
        return frame
    mask = pd.Series(True, index=frame.index)
    for col in _DATE_COLUMNS:
        if col in frame.columns:
            parsed = pd.to_datetime(frame[col], errors="coerce")
            valid = parsed.notna()
            if valid.any():
                mask &= (~valid) | (parsed <= cutoff)
    return frame.loc[mask].copy()


class TruncatedProvider:
    """Proxy around any SAA data provider that hard-truncates reads at ``cutoff``."""

    def __init__(self, provider: Any, cutoff: str | pd.Timestamp) -> None:
        self._provider = provider
        self.cutoff = pd.Timestamp(cutoff).normalize()

    def _cap_end(self, end: str | pd.Timestamp | None) -> str:
        if end is None:
            return self.cutoff.strftime("%Y-%m-%d")
        ts = min(pd.Timestamp(end).normalize(), self.cutoff)
        return ts.strftime("%Y-%m-%d")

    def _cap_request(self, obj: Any) -> Any:
        if hasattr(obj, "end"):
            capped_end = self._cap_end(obj.end)
            if hasattr(obj, "__dataclass_fields__"):
                from dataclasses import replace

                return replace(obj, end=capped_end)
        return obj

    def read(self, request: Any, *args: Any, **kwargs: Any) -> pd.DataFrame:
        request = self._cap_request(request)
        if args:
            args = tuple(self._cap_request(a) for a in args)
        if "request" in kwargs:
            kwargs["request"] = self._cap_request(kwargs["request"])
        if "end" in kwargs and kwargs["end"] is not None:
            kwargs["end"] = self._cap_end(kwargs["end"])
        result = self._provider.read(request, *args, **kwargs)
        if isinstance(result, pd.DataFrame):
            return _truncate_frame(result, self.cutoff)
        return result

    def universe(self, name: str, date: str, *args: Any, **kwargs: Any) -> Any:
        capped = self._cap_end(date)
        return self._provider.universe(name, capped, *args, **kwargs)

    def __getattr__(self, item: str) -> Any:
        attr = getattr(self._provider, item)
        if not callable(attr):
            return attr

        def _wrapped(*args: Any, **kwargs: Any) -> Any:
            if "end" in kwargs and kwargs["end"] is not None:
                kwargs["end"] = self._cap_end(kwargs["end"])
            if "date" in kwargs and kwargs["date"] is not None:
                kwargs["date"] = self._cap_end(kwargs["date"])
            out = attr(*args, **kwargs)
            if isinstance(out, pd.DataFrame):
                return _truncate_frame(out, self.cutoff)
            return out

        return _wrapped


def _canonical_signals(signals: pd.DataFrame) -> pd.DataFrame:
    if signals is None or signals.empty:
        return pd.DataFrame(columns=["signal_date", "stock_code", "target_weight"])
    out = signals.copy()
    if "signal_date" in out.columns:
        out["signal_date"] = pd.to_datetime(out["signal_date"]).dt.normalize()
    if "stock_code" in out.columns:
        out["stock_code"] = out["stock_code"].astype(str)
    sort_cols = [c for c in ("signal_date", "stock_code") if c in out.columns]
    if sort_cols:
        out = out.sort_values(sort_cols).reset_index(drop=True)
    return out


def _compare_signal_slices(
    left: pd.DataFrame,
    right: pd.DataFrame,
    *,
    atol: float = 1e-9,
) -> tuple[bool, float, float]:
    """Compare two canonical signal frames on stock set Jaccard and weight diff."""
    l_can = _canonical_signals(left)
    r_can = _canonical_signals(right)
    l_codes = set(l_can["stock_code"]) if "stock_code" in l_can.columns else set()
    r_codes = set(r_can["stock_code"]) if "stock_code" in r_can.columns else set()
    if not l_codes and not r_codes:
        return True, 1.0, 0.0
    union = l_codes | r_codes
    jaccard = len(l_codes & r_codes) / len(union) if union else 1.0
    if jaccard < 1.0 or len(l_can) != len(r_can):
        return False, float(jaccard), float("inf")
    max_diff = 0.0
    for col in ("target_weight", "score", "signal_strength"):
        if col in l_can.columns and col in r_can.columns:
            lv = pd.to_numeric(l_can[col], errors="coerce").to_numpy(dtype=float)
            rv = pd.to_numeric(r_can[col], errors="coerce").to_numpy(dtype=float)
            both_nan = np.isnan(lv) & np.isnan(rv)
            if not np.all(both_nan | np.isclose(lv, rv, atol=atol, rtol=0.0)):
                diffs = np.abs(np.where(both_nan, 0.0, lv - rv))
                max_diff = max(max_diff, float(np.nanmax(diffs)) if diffs.size else float("inf"))
                return False, float(jaccard), max_diff
            diffs = np.abs(np.where(both_nan, 0.0, lv - rv))
            if diffs.size:
                max_diff = max(max_diff, float(np.nanmax(diffs)))
    return True, float(jaccard), max_diff


def select_cutoff_dates(signal_dates: pd.Series, n_cutoffs: int = 5) -> list[pd.Timestamp]:
    """Deterministically pick ``n_cutoffs`` interior/tail dates across the signal span."""
    unique = sorted(pd.to_datetime(signal_dates).dropna().dt.normalize().unique())
    if not unique:
        return []
    if len(unique) <= n_cutoffs:
        return [pd.Timestamp(d) for d in unique]
    # Pick evenly spaced indices avoiding index 0 (warmup edge) while including near-end.
    positions = np.linspace(max(1, len(unique) // 5), len(unique) - 1, n_cutoffs)
    picked = sorted({int(round(pos)) for pos in positions})
    return [pd.Timestamp(unique[idx]) for idx in picked]


def check_determinism(
    run_fn: Callable[[Any, str], pd.DataFrame],
    provider: Any,
    end: str,
    *,
    atol: float = 1e-12,
) -> dict[str, object]:
    """Verify 0-seed determinism by running a strategy builder twice on identical inputs."""
    first = run_fn(provider, end)
    second = run_fn(provider, end)
    ok, jaccard, max_diff = _compare_signal_slices(first, second, atol=atol)
    return {
        "deterministic": bool(ok),
        "determinism_jaccard": jaccard,
        "determinism_max_diff": max_diff,
        "status": "PASS" if ok else "DATA_BLOCKED",
        "reason": "deterministic_ok" if ok else "NON_DETERMINISTIC_SIGNALS",
    }


def check_causal_truncation(
    run_fn: Callable[[Any, str], pd.DataFrame],
    provider: Any,
    full_signals: pd.DataFrame,
    cutoff_dates: list[str | pd.Timestamp] | None = None,
    *,
    n_cutoffs: int = 5,
    atol: float = 1e-9,
) -> dict[str, object]:
    """Re-run strategy builder on truncated providers at multiple cutoffs to catch lookahead."""
    full_can = _canonical_signals(full_signals)
    if full_can.empty or "signal_date" not in full_can.columns:
        return {
            "causal_passed": True,
            "cutoffs_tested": 0,
            "cutoffs_failed": 0,
            "min_jaccard": 1.0,
            "max_abs_diff": 0.0,
            "status": "PASS",
            "reason": "no_signals_to_audit",
        }
    cutoffs = (
        [pd.Timestamp(d).normalize() for d in cutoff_dates]
        if cutoff_dates is not None
        else select_cutoff_dates(full_can["signal_date"], n_cutoffs=n_cutoffs)
    )
    failed = 0
    min_jaccard = 1.0
    max_diff = 0.0
    failed_dates: list[str] = []
    for cutoff in cutoffs:
        trunc_provider = TruncatedProvider(provider, cutoff)
        trunc_signals = _canonical_signals(run_fn(trunc_provider, cutoff.strftime("%Y-%m-%d")))
        full_slice = full_can[full_can["signal_date"].eq(cutoff)]
        trunc_slice = trunc_signals[trunc_signals["signal_date"].eq(cutoff)] if not trunc_signals.empty else trunc_signals
        ok, jacc, diff = _compare_signal_slices(full_slice, trunc_slice, atol=atol)
        min_jaccard = min(min_jaccard, jacc)
        max_diff = max(max_diff, diff)
        if not ok:
            failed += 1
            failed_dates.append(cutoff.strftime("%Y-%m-%d"))
    passed = failed == 0
    return {
        "causal_passed": bool(passed),
        "cutoffs_tested": len(cutoffs),
        "cutoffs_failed": failed,
        "failed_cutoffs": ",".join(failed_dates),
        "min_jaccard": float(min_jaccard),
        "max_abs_diff": float(max_diff),
        "status": "PASS" if passed else "DATA_BLOCKED",
        "reason": "causal_truncation_ok" if passed else f"CAUSAL_TRUNCATION_LEAK:{','.join(failed_dates)}",
    }


def causality_audit_board(
    strategy_id: str,
    run_fn: Callable[[Any, str], pd.DataFrame],
    provider: Any,
    full_signals: pd.DataFrame,
    end: str,
    *,
    cutoff_dates: list[str | pd.Timestamp] | None = None,
    n_cutoffs: int = 5,
) -> pd.DataFrame:
    """Produce a single-row causality + determinism board consumable by ``decision_table``."""
    det = check_determinism(run_fn, provider, end)
    causal = check_causal_truncation(run_fn, provider, full_signals, cutoff_dates=cutoff_dates, n_cutoffs=n_cutoffs)
    status = "PASS" if (det["deterministic"] and causal["causal_passed"]) else "DATA_BLOCKED"
    reasons = [r for r in (det["reason"], causal["reason"]) if not str(r).endswith("_ok") and r != "no_signals_to_audit"]
    return pd.DataFrame(
        [
            {
                "strategy_id": strategy_id,
                "status": status,
                "deterministic": det["deterministic"],
                "causal_passed": causal["causal_passed"],
                "cutoffs_tested": causal["cutoffs_tested"],
                "cutoffs_failed": causal["cutoffs_failed"],
                "min_jaccard": causal["min_jaccard"],
                "max_abs_diff": causal["max_abs_diff"],
                "reason": ";".join(reasons) if reasons else "ok",
            }
        ]
    )


__all__ = [
    "TruncatedProvider",
    "causality_audit_board",
    "check_causal_truncation",
    "check_determinism",
    "select_cutoff_dates",
]
