"""Strategy-level robustness tests: Block Bootstrap, Placebo, and EW vs SqrtCapWt ablation."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd


def _sharpe_np(arr: np.ndarray) -> float:
    if arr.size < 2:
        return float("nan")
    std = float(np.std(arr, ddof=1))
    if not math.isfinite(std) or std <= 0.0:
        return float("nan")
    return float(np.mean(arr) / std * math.sqrt(252.0))


def _mdd_np(arr: np.ndarray) -> float:
    if arr.size == 0:
        return float("nan")
    nav = np.cumprod(1.0 + arr)
    peak = np.maximum.accumulate(nav)
    return float(np.min(nav / peak - 1.0))


def block_bootstrap_metrics(
    returns: pd.Series,
    *,
    block_size: int = 20,
    n_boot: int = 1000,
    mdd_threshold: float = -0.15,
    seed: int = 42,
) -> dict[str, float | int]:
    """Circular block bootstrap for Sharpe CI and max-drawdown tail probability."""
    arr = pd.to_numeric(returns, errors="coerce").dropna().to_numpy(dtype=float)
    n = arr.size
    if n < max(block_size, 20):
        return {
            "n_obs": int(n),
            "sr_p05": float("nan"),
            "sr_p50": float("nan"),
            "mdd_p95": float("nan"),
            "prob_mdd_better_than_threshold": float("nan"),
        }
    rng = np.random.default_rng(seed)
    n_blocks = int(math.ceil(n / block_size))
    srs = np.empty(n_boot, dtype=float)
    mdds = np.empty(n_boot, dtype=float)
    for b in range(n_boot):
        starts = rng.integers(0, n, size=n_blocks)
        idx = np.concatenate([(s + np.arange(block_size)) % n for s in starts])[:n]
        sample = arr[idx]
        srs[b] = _sharpe_np(sample)
        mdds[b] = _mdd_np(sample)
    valid_sr = srs[np.isfinite(srs)]
    valid_mdd = mdds[np.isfinite(mdds)]
    return {
        "n_obs": int(n),
        "sr_p05": float(np.percentile(valid_sr, 5)) if valid_sr.size else float("nan"),
        "sr_p50": float(np.percentile(valid_sr, 50)) if valid_sr.size else float("nan"),
        "mdd_p95": float(np.percentile(valid_mdd, 5)) if valid_mdd.size else float("nan"),
        "prob_mdd_better_than_threshold": float(np.mean(valid_mdd >= mdd_threshold)) if valid_mdd.size else float("nan"),
    }


def placebo_permutation_test(
    strategy_returns: pd.Series,
    *,
    n_perm: int = 100,
    block_size: int = 5,
    seed: int = 42,
) -> dict[str, float | int | bool]:
    """Block sign-flip placebo test against zero-expectation null distribution."""
    arr = pd.to_numeric(strategy_returns, errors="coerce").dropna().to_numpy(dtype=float)
    n = arr.size
    obs_sr = _sharpe_np(arr)
    if n < max(block_size * 2, 20) or not math.isfinite(obs_sr):
        return {
            "observed_sharpe": obs_sr,
            "null_mean_sharpe": float("nan"),
            "placebo_p": float("nan"),
            "n_perm": 0,
            "placebo_passed": False,
        }
    rng = np.random.default_rng(seed)
    n_blocks = int(math.ceil(n / block_size))
    null_srs = np.empty(n_perm, dtype=float)
    for i in range(n_perm):
        signs = rng.choice([-1.0, 1.0], size=n_blocks)
        expanded = np.repeat(signs, block_size)[:n]
        null_srs[i] = _sharpe_np(arr * expanded)
    valid = null_srs[np.isfinite(null_srs)]
    # Smoothed empirical p-value (k + 1) / (N + 1)
    p_val = float((np.sum(valid >= obs_sr) + 1) / (valid.size + 1)) if valid.size else float("nan")
    return {
        "observed_sharpe": float(obs_sr),
        "null_mean_sharpe": float(np.mean(valid)) if valid.size else float("nan"),
        "placebo_p": p_val,
        "n_perm": int(valid.size),
        "placebo_passed": bool(math.isfinite(p_val) and p_val < 0.05),
    }


def reweight_signals_sqrt_cap(
    signals: pd.DataFrame,
    market_caps: pd.DataFrame,
    *,
    cap_col: str = "circ_mv_cny",
) -> pd.DataFrame:
    """Re-weight a strategy's signals by ``sqrt(market_cap)`` preserving daily gross weight."""
    if signals.empty:
        return signals.copy()
    out = signals.copy()
    caps = market_caps[["trade_date", "stock_code", cap_col]].copy()
    caps["trade_date"] = pd.to_datetime(caps["trade_date"]).dt.normalize()
    out["_sig_dt"] = pd.to_datetime(out["signal_date"]).dt.normalize()
    merged = out.merge(
        caps.rename(columns={"trade_date": "_sig_dt"}),
        on=["_sig_dt", "stock_code"],
        how="left",
    )
    cap_vals = pd.to_numeric(merged[cap_col], errors="coerce").clip(lower=0.0)
    raw_sqrt = np.sqrt(cap_vals)
    # Fallback to median sqrt cap when a constituent is missing cap on that date
    grouped_med = raw_sqrt.groupby(merged["_sig_dt"]).transform("median").fillna(1.0)
    score = raw_sqrt.fillna(grouped_med).replace(0.0, np.nan).fillna(1.0)
    orig_w = pd.to_numeric(merged["target_weight"], errors="coerce").fillna(0.0)
    gross_by_day = orig_w.abs().groupby(merged["_sig_dt"]).transform("sum")
    score_sum = score.groupby(merged["_sig_dt"]).transform("sum")
    merged["target_weight"] = np.where(
        score_sum > 0.0,
        np.sign(orig_w) * gross_by_day * (score / score_sum),
        orig_w,
    )
    return merged.drop(columns=["_sig_dt", cap_col])


__all__ = [
    "block_bootstrap_metrics",
    "placebo_permutation_test",
    "reweight_signals_sqrt_cap",
]
