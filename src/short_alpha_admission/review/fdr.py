"""Benjamini-Hochberg / Benjamini-Yekutieli FDR multiple-testing correction."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd


def adjust_pvalues_fdr(
    p_values: list[float] | np.ndarray | pd.Series,
    *,
    method: str = "bh",
) -> np.ndarray:
    """Return FDR-adjusted q-values (``bh`` or ``bhy``) without external dependencies."""
    arr = np.asarray(p_values, dtype=float)
    q_out = np.full(arr.shape, np.nan, dtype=float)
    valid_mask = np.isfinite(arr) & (arr >= 0.0) & (arr <= 1.0)
    m = int(valid_mask.sum())
    if m == 0:
        return q_out
    valid_p = arr[valid_mask]
    order = np.argsort(valid_p)
    ranked_p = valid_p[order]
    ranks = np.arange(1, m + 1, dtype=float)
    if method.lower() == "bhy":
        c_m = float(np.sum(1.0 / ranks))
    elif method.lower() == "bh":
        c_m = 1.0
    else:
        raise ValueError(f"Unsupported FDR method: {method!r}")
    raw_q = ranked_p * (m * c_m) / ranks
    # Enforce monotonicity from largest rank down to 1
    adj_q = np.minimum.accumulate(raw_q[::-1])[::-1]
    adj_q = np.clip(adj_q, 0.0, 1.0)
    restored = np.empty(m, dtype=float)
    restored[order] = adj_q
    q_out[valid_mask] = restored
    return q_out


def fdr_board(
    p_value_map: dict[str, float],
    *,
    alpha: float = 0.10,
    method: str = "bh",
) -> pd.DataFrame:
    """Compute per-strategy FDR q-values and pass/fail flags."""
    if not p_value_map:
        return pd.DataFrame(columns=["strategy_id", "p_value", "fdr_q", "fdr_status", "fdr_passed"])
    sids = list(p_value_map.keys())
    pvals = [float(p_value_map[s]) for s in sids]
    qvals = adjust_pvalues_fdr(pvals, method=method)
    rows = []
    for sid, pv, qv in zip(sids, pvals, qvals):
        ready = math.isfinite(float(qv))
        rows.append(
            {
                "strategy_id": sid,
                "p_value": pv,
                "fdr_q": float(qv),
                "fdr_status": "READY" if ready else "UNAVAILABLE",
                "fdr_passed": bool(ready and float(qv) < alpha),
            }
        )
    return pd.DataFrame(rows)


__all__ = ["adjust_pvalues_fdr", "fdr_board"]
