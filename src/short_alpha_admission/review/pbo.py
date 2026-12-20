"""Direction-aligned Combinatorially Symmetric Cross-Validation (CSCV) PBO.

Ported cleanly from ``analysis_v2/evaluation/statistics/robustness/pbo.py`` with
zero external framework dependencies.
"""
from __future__ import annotations

from itertools import combinations
import math

import numpy as np
import pandas as pd


def _sharpe(matrix: np.ndarray) -> np.ndarray:
    if matrix.shape[0] < 2:
        return np.full(matrix.shape[1], np.nan, dtype=float)
    mean = np.nanmean(matrix, axis=0)
    std = np.nanstd(matrix, axis=0, ddof=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        sr = np.where(std > 0.0, mean / std * math.sqrt(252.0), 0.0)
    return np.where(np.isfinite(sr), sr, -np.inf)


def compute_pbo(
    variant_returns: pd.DataFrame,
    *,
    n_blocks: int = 8,
    purge: int = 5,
    threshold: float = 0.50,
) -> dict[str, float | int | bool | str]:
    """Compute Probability of Backtest Overfitting (Bailey et al., 2015) via CSCV.

    Parameters
    ----------
    variant_returns : pd.DataFrame
        Columns are candidate strategy variants in the same experiment family,
        rows are aligned daily net returns.
    n_blocks : int
        Even number of contiguous time blocks (default 8 -> C(8,4) = 70 splits).
    purge : int
        Number of boundary rows dropped between adjacent IS/OOS blocks.
    threshold : float
        Maximum acceptable PBO probability (default 0.50).
    """
    if variant_returns is None or variant_returns.empty or variant_returns.shape[1] < 2:
        return {
            "status": "UNAVAILABLE",
            "pbo": float("nan"),
            "n_variants": 0 if variant_returns is None else int(variant_returns.shape[1]),
            "n_splits": 0,
            "median_logit": float("nan"),
            "passed": False,
        }
    if n_blocks < 4 or n_blocks % 2 != 0:
        raise ValueError("n_blocks must be an even integer >= 4")
    clean = variant_returns.apply(pd.to_numeric, errors="coerce").dropna(how="all")
    n_rows, n_variants = clean.shape
    block_size = n_rows // n_blocks
    if block_size <= max(purge, 2):
        return {
            "status": "INSUFFICIENT_SAMPLE",
            "pbo": float("nan"),
            "n_variants": int(n_variants),
            "n_splits": 0,
            "median_logit": float("nan"),
            "passed": False,
        }
    arr = clean.iloc[: block_size * n_blocks].to_numpy(dtype=float)
    blocks = [arr[i * block_size : (i + 1) * block_size] for i in range(n_blocks)]
    half = n_blocks // 2
    logits: list[float] = []
    underperform_count = 0

    for is_idx in combinations(range(n_blocks), half):
        is_set = set(is_idx)
        oos_idx = [i for i in range(n_blocks) if i not in is_set]
        is_parts = []
        oos_parts = []
        for idx in is_idx:
            blk = blocks[idx]
            if purge > 0 and (idx + 1) in oos_idx and len(blk) > purge:
                blk = blk[:-purge]
            is_parts.append(blk)
        for idx in oos_idx:
            blk = blocks[idx]
            if purge > 0 and (idx - 1) in is_set and len(blk) > purge:
                blk = blk[purge:]
            oos_parts.append(blk)
        is_mat = np.vstack(is_parts)
        oos_mat = np.vstack(oos_parts)
        is_sr = _sharpe(is_mat)
        oos_sr = _sharpe(oos_mat)
        best_col = int(np.argmax(is_sr))
        # Relative OOS rank of IS winner in (0, 1)
        rank = float(np.sum(oos_sr <= oos_sr[best_col])) / float(n_variants + 1)
        rank = min(max(rank, 1e-6), 1.0 - 1e-6)
        logit = math.log(rank / (1.0 - rank))
        logits.append(logit)
        if logit <= 0.0:
            underperform_count += 1

    n_splits = len(logits)
    pbo = underperform_count / n_splits if n_splits else float("nan")
    return {
        "status": "READY",
        "pbo": float(pbo),
        "n_variants": int(n_variants),
        "n_splits": int(n_splits),
        "median_logit": float(np.median(logits)) if logits else float("nan"),
        "passed": bool(math.isfinite(pbo) and pbo < threshold),
    }


__all__ = ["compute_pbo"]
