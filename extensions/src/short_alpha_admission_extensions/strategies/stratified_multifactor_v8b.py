"""Stratified Multi-Pool Multi-Factor V8b Strategy for Short-Alpha-Admission (SAA).

100% self-contained, zero-external-dependency SAA production implementation of
the 10-year OOS validated **V8b (`V8b_C4_Mod45_EW_+CrowdBrake`)** strategy
(pure Python standard library + NumPy + Pandas + SAA internal market-data
helpers; ZERO imports of ``factor_evaluation``, ``factor_compute``, or ``scipy``):

1. **Core-4 Stratified Pools (Strictly Causal Cross-Sectional Median Splits)**:
   - ``cap_small``: ``circ_mv < median`` (6 pure-OHLCV/turnover/amount factors)
   - ``vol_high``: ``vol20 >= median`` (5 pure-OHLCV/turnover/amount factors)
   - ``beta_high``: ``beta60 >= median`` (5 pure-OHLCV/turnover/amount factors)
   - ``comp_highvol_momup``: ``rank(vol20) + rank(mom60) >= median`` (6 factors)
2. **Causal Empirical-Bayes Shrunk-IR Pool Allocator**:
   - Strictly lagged (``lag=1``, using only completed historical monthly periods)
     75% expanding + 25% 12-month rolling Spearman Rank-IC IR, 64-step bisection
     projection onto ``[0.05, 0.40]`` simplex, EMA ``alpha=0.25``.
3. **Orthogonalized MONEY_FLOW Cluster #5 (20% Blend)**:
   - 3 admitted factors (``smart_money_vwap_20``, ``turnover_shock_20_120``,
     ``up_down_vol_asym_20``), cross-sectionally rank-standardized and
     Löwdin-symmetrically orthogonalized on each rebalance date.
4. **ModBuf45 Hard Execution Engine**:
   - Entry Top 30 / Exit Rank 60 buffer, equal-weight base, hard single-name cap
     ``<= 6%``, hard industry/sector cap ``<= 20%``, hard monthly one-way
     turnover cap ``<= 45%``.
5. **Strictly Lagged Causal Crowding Brake Overlay (Default: ``crowd_brake``)**:
   - Daily turnover-spread z-score + 20-day top-quintile co-movement z-score
     standardized strictly against trailing ``z_window=126`` past observations;
     when lagged ``crowding_score >= 1.5``, scales total equity ``target_weight``
     to ``0.50`` (50% de-risk to cash/bond ballast). Optional ``all_weather_ma60``
     (V8c) and ``pure_long`` (V8a) modes are also supported via ``overlay_mode``.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider

from .factor_utils import attach_adjusted_close
from .jq_complement_common import (
    emit_signals,
    load_price_panel,
    mark_tradable_flags,
    rebalance_dates,
    with_industry,
)

STRATEGY_ID = "stratified_multifactor_v8b"
STRATEGY_VERSION = "v8b"
FAMILY = "stratified_multifactor_v8b"
HOLD_DAYS = 20

DEFAULT_TOP_N = 30
DEFAULT_HOLD_BUF = 60
DEFAULT_ADV_MIN = 30_000_000.0
DEFAULT_IND_CAP = 0.20
DEFAULT_MAX_SINGLE_WEIGHT = 0.06
DEFAULT_MAX_TURNOVER = 0.45
DEFAULT_MF_WEIGHT = 0.20
DEFAULT_CROWDING_THRESHOLD = 1.5
DEFAULT_CROWDING_EQUITY_WEIGHT = 0.50
DEFAULT_MIN_NAMES = 15

OverlayMode = Literal["crowd_brake", "all_weather_ma60", "pure_long"]

CORE4_POOL_FACTORS: dict[str, tuple[tuple[str, float], ...]] = {
    "cap_small": (
        ("llr_low_corr_amt", 1.0),
        ("cl_resid_low_turn_vol", 1.0),
        ("vpt_windowed_20", -1.0),
        ("alpha191_094", -1.0),
        ("force_index_ma", -1.0),
        ("amount", -1.0),
    ),
    "vol_high": (
        ("llr_low_corr_amt", 1.0),
        ("salience_str_20d", 1.0),
        ("corwin_schultz_spread", -1.0),
        ("cl_resid_low_turn_vol", 1.0),
        ("turnover_volatility", -1.0),
    ),
    "beta_high": (
        ("prod_low_volume_var", 1.0),
        ("turnover_volatility", -1.0),
        ("cl_resid_low_turn_vol", 1.0),
        ("corwin_schultz_spread", -1.0),
        ("alpha191_092", -1.0),
    ),
    "comp_highvol_momup": (
        ("prod_low_volume_var", 1.0),
        ("cl_resid_low_turn_vol", 1.0),
        ("corwin_schultz_spread", -1.0),
        ("defense_amount_trend", 1.0),
        ("turn_stability_20_60", 1.0),
        ("low_intraday_range_20d", 1.0),
    ),
}

MONEY_FLOW_FACTORS: tuple[str, ...] = (
    "smart_money_vwap_20",
    "turnover_shock_20_120",
    "up_down_vol_asym_20",
)

_STD_TOL: float = 1e-12


# ---------------------------------------------------------------------------
# 1. Pure NumPy/Pandas Cross-Sectional & Causal Statistical Primitives
# ---------------------------------------------------------------------------


def _safe_div(num: pd.DataFrame, den: pd.DataFrame) -> pd.DataFrame:
    return num / den.replace(0.0, np.nan)


def _zscore_cs(df: pd.DataFrame, mask: pd.DataFrame) -> pd.DataFrame:
    masked = df.where(mask)
    mu = masked.mean(axis=1)
    sd = masked.std(axis=1)
    sd = sd.where(sd > _STD_TOL)
    return masked.sub(mu, axis=0).div(sd, axis=0).clip(-3.0, 3.0)


def _cs_z_unmasked(df: pd.DataFrame) -> pd.DataFrame:
    mu = df.mean(axis=1)
    sd = df.std(axis=1)
    sd = sd.where(sd > _STD_TOL)
    return df.sub(mu, axis=0).div(sd, axis=0)


def _average_rank_times_two(values: np.ndarray) -> np.ndarray:
    """Exact tie-averaged 1-based ranks multiplied by 2 (pure NumPy)."""
    n = values.size
    order = np.argsort(values, kind="mergesort")
    sorted_vals = values[order]
    ranks2 = np.empty(n, dtype=np.int64)
    i = 0
    while i < n:
        j = i + 1
        while j < n and sorted_vals[j] == sorted_vals[i]:
            j += 1
        ranks2[order[i:j]] = i + j + 1
        i = j
    return ranks2


def _fast_rank_ic_series(
    f_arr: np.ndarray,
    r_arr: np.ndarray,
    mask_arr: np.ndarray,
    min_obs: int = 10,
) -> np.ndarray:
    """Exact Spearman Rank-IC per rebalance date."""
    n_dates = f_arr.shape[0]
    out = np.full(n_dates, np.nan, dtype=np.float64)
    for i in range(n_dates):
        valid = mask_arr[i] & ~np.isnan(f_arr[i]) & ~np.isnan(r_arr[i])
        if int(valid.sum()) < min_obs:
            continue
        x = f_arr[i, valid]
        y = r_arr[i, valid]
        if float(np.std(x, ddof=0)) < _STD_TOL or float(np.std(y, ddof=0)) < _STD_TOL:
            continue
        rx = _average_rank_times_two(x).astype(np.float64)
        ry = _average_rank_times_two(y).astype(np.float64)
        dx = rx - rx.mean()
        dy = ry - ry.mean()
        denom = math.sqrt(float(np.dot(dx, dx) * np.dot(dy, dy)))
        if denom > 0.0:
            c = float(np.dot(dx, dy) / denom)
            out[i] = max(-1.0, min(1.0, c))
    return out


def _standardize_vec(x: np.ndarray) -> np.ndarray:
    mu = float(np.mean(x))
    xc = x - mu
    sd = float(np.std(xc, ddof=0))
    if sd <= _STD_TOL:
        return np.zeros_like(x)
    return xc / sd


def _lowdin_orthogonalize_monthly(
    factors: dict[str, pd.DataFrame],
    eligible: pd.DataFrame,
    min_cross_section: int = 10,
) -> dict[str, pd.DataFrame]:
    """Cross-sectional rank + Löwdin symmetric orthogonalization (pure NumPy)."""
    ordered_names = tuple(factors.keys())
    dates = eligible.index
    assets = eligible.columns
    k = len(ordered_names)
    t_len = len(dates)
    n_len = len(assets)

    in_cube = np.stack(
        [
            factors[nm].reindex(index=dates, columns=assets).to_numpy(dtype=np.float64)
            for nm in ordered_names
        ],
        axis=0,
    )
    elig_arr = eligible.to_numpy(dtype=bool)
    out_cube = np.full((k, t_len, n_len), np.nan, dtype=np.float64)

    for t in range(t_len):
        joint_mask = elig_arr[t].copy()
        for i in range(k):
            joint_mask &= np.isfinite(in_cube[i, t])
        m = int(np.sum(joint_mask))
        if m < max(min_cross_section, k + 1):
            continue

        z = np.empty((m, k), dtype=np.float64)
        for i in range(k):
            col = _average_rank_times_two(in_cube[i, t, joint_mask]).astype(np.float64)
            z[:, i] = _standardize_vec(col)

        gram = (z.T @ z) / float(m)
        eigvals, eigvecs = np.linalg.eigh(gram)
        if float(np.min(eigvals)) <= 1e-8:
            continue
        inv_sqrt = 1.0 / np.sqrt(eigvals)
        transform = eigvecs @ np.diag(inv_sqrt) @ eigvecs.T
        z_orth = z @ transform

        for i in range(k):
            out_cube[i, t, joint_mask] = _standardize_vec(z_orth[:, i])

    return {
        nm: pd.DataFrame(out_cube[i], index=dates, columns=assets)
        for i, nm in enumerate(ordered_names)
    }


def _shrunk_ir_weights(
    ic_frame: pd.DataFrame,
    *,
    expanding_weight: float = 0.75,
    rolling_window: int = 12,
    min_periods: int = 6,
    ema_alpha: float = 0.25,
    max_weight: float = 0.40,
    min_weight: float = 0.05,
    lag: int = 1,
) -> pd.DataFrame:
    """Strictly causal slow Empirical-Bayes shrunk-IR pool weights."""
    if lag < 1:
        raise ValueError(f"lag must be >= 1 to guarantee causality, got {lag}")
    ic_sorted = ic_frame.sort_index()
    vals = ic_sorted.to_numpy(dtype=np.float64, copy=False)
    n_rows, n_cols = vals.shape
    w_out = np.empty((n_rows, n_cols), dtype=np.float64)
    prev_w = np.full(n_cols, 1.0 / float(n_cols), dtype=np.float64)

    for t in range(n_rows):
        end = t - lag + 1
        if end < min_periods:
            w_out[t] = prev_w
            continue

        hist = vals[:end]
        raw_ir = np.zeros(n_cols, dtype=np.float64)
        for j in range(n_cols):
            col_h = hist[:, j]
            col_h = col_h[np.isfinite(col_h)]
            if col_h.size < min_periods:
                raw_ir[j] = 0.0
                continue
            sd_exp = float(col_h.std(ddof=1))
            ir_exp = float(col_h.mean()) / (sd_exp + 1e-8)
            sub_r = col_h[-rolling_window:] if col_h.size >= rolling_window else col_h
            if sub_r.size >= min(4, min_periods):
                sd_r = float(sub_r.std(ddof=1))
                ir_rol = float(sub_r.mean()) / (sd_r + 1e-8)
            else:
                ir_rol = ir_exp
            raw_ir[j] = max(
                expanding_weight * ir_exp + (1.0 - expanding_weight) * ir_rol, 0.0
            )

        ir_sum = float(raw_ir.sum())
        if ir_sum <= 1e-12:
            target = np.full(n_cols, 1.0 / float(n_cols), dtype=np.float64)
        else:
            target = raw_ir / ir_sum

        lo_tau = float(np.min(target)) - max_weight
        hi_tau = float(np.max(target)) - min_weight
        for _ in range(64):
            mid_tau = 0.5 * (lo_tau + hi_tau)
            if float(np.clip(target - mid_tau, min_weight, max_weight).sum()) > 1.0:
                lo_tau = mid_tau
            else:
                hi_tau = mid_tau
        target = np.clip(target - 0.5 * (lo_tau + hi_tau), min_weight, max_weight)

        cur_w = (1.0 - ema_alpha) * prev_w + ema_alpha * target
        cur_w = cur_w / float(cur_w.sum())
        w_out[t] = cur_w
        prev_w = cur_w

    return pd.DataFrame(w_out, index=ic_sorted.index, columns=ic_sorted.columns)


# ---------------------------------------------------------------------------
# 2. Deterministic Causal Dynamic Spectral Clustering
# ---------------------------------------------------------------------------


def _spectral_bipartition(
    corr_mat: np.ndarray, indices: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Deterministic normalized-Laplacian Fiedler bipartition (pure NumPy)."""
    n = indices.size
    if n < 6:
        return indices, np.empty(0, dtype=np.int64)
    sub = corr_mat[np.ix_(indices, indices)]
    aff = np.maximum(sub, 0.0)
    np.fill_diagonal(aff, 0.0)
    deg = aff.sum(axis=1)
    if float(deg.min()) <= 1e-12:
        _, vecs = np.linalg.eigh(sub)
        v = vecs[:, -2]
    else:
        inv_sqrt_d = 1.0 / np.sqrt(deg)
        lap = np.eye(n) - (inv_sqrt_d[:, None] * aff) * inv_sqrt_d[None, :]
        _, vecs = np.linalg.eigh(lap)
        v = vecs[:, 1]
    max_pos = int(np.argmax(np.abs(v)))
    if v[max_pos] < 0.0:
        v = -v
    med = float(np.median(v))
    left = indices[v >= med]
    right = indices[v < med]
    if left.size < 3 or right.size < 3:
        order = np.argsort(v, kind="mergesort")
        mid = n // 2
        left = indices[order[mid:]]
        right = indices[order[:mid]]
    return left, right


def _dynamic_cluster_labels(
    close: pd.DataFrame,
    *,
    window: int = 60,
    rebalance_step: int = 20,
    n_splits: int = 2,
) -> np.ndarray:
    """Strictly causal dynamic correlation cluster labels (pure NumPy)."""
    ret_arr = close.pct_change(fill_method=None).to_numpy(dtype=np.float64, copy=False)
    n_dates, n_cols = ret_arr.shape
    labels = np.full((n_dates, n_cols), -1, dtype=np.int32)
    min_obs = max(15, window // 2)
    last_lbl = np.full(n_cols, -1, dtype=np.int32)

    for t in range(n_dates):
        if t >= min_obs and ((t - min_obs) % rebalance_step == 0):
            start = max(0, t - window + 1)
            sub_r = ret_arr[start : t + 1]
            valid_counts = np.sum(np.isfinite(sub_r), axis=0)
            v_cols = np.where(valid_counts >= min_obs)[0]
            cur_lbl = np.full(n_cols, -1, dtype=np.int32)

            if v_cols.size >= 2:
                x = sub_r[:, v_cols]
                with np.errstate(invalid="ignore", divide="ignore"):
                    mu = np.nanmean(x, axis=0, keepdims=True)
                    xc = np.where(np.isfinite(x), x - mu, 0.0)
                    sd = np.sqrt(np.sum(xc * xc, axis=0, keepdims=True))
                    xn = np.where(sd > 1e-12, xc / sd, 0.0)
                    corr_mat = np.clip(xn.T @ xn, -1.0, 1.0)
                np.fill_diagonal(corr_mat, 1.0)

                groups: list[np.ndarray] = [np.arange(v_cols.size, dtype=np.int64)]
                for _ in range(n_splits):
                    next_groups: list[np.ndarray] = []
                    for g in groups:
                        if g.size >= 6:
                            l_g, r_g = _spectral_bipartition(corr_mat, g)
                            if l_g.size > 0:
                                next_groups.append(l_g)
                            if r_g.size > 0:
                                next_groups.append(r_g)
                        else:
                            next_groups.append(g)
                    groups = next_groups

                for k, mem in enumerate(groups, start=1):
                    cur_lbl[v_cols[mem]] = k

            last_lbl = cur_lbl
        labels[t] = last_lbl
    return labels


def _cluster_demean(df: pd.DataFrame, labels: np.ndarray) -> pd.DataFrame:
    arr = df.to_numpy(dtype=np.float64, copy=False)
    out = np.full_like(arr, np.nan, dtype=np.float64)
    n_dates = arr.shape[0]
    for t in range(n_dates):
        row = arr[t]
        lbl = labels[t]
        valid = np.isfinite(row) & (lbl > 0)
        if not np.any(valid):
            continue
        for k in np.unique(lbl[valid]):
            m = valid & (lbl == k)
            if int(np.sum(m)) >= 2:
                out[t, m] = row[m] - float(np.mean(row[m]))
    return pd.DataFrame(out, index=df.index, columns=df.columns)


# ---------------------------------------------------------------------------
# 3. Exact Inlined Core-4 & MONEY_FLOW Factors
# ---------------------------------------------------------------------------


def _salience_str_20d(
    close: pd.DataFrame, window: int = 20, delta: float = 0.7
) -> pd.DataFrame:
    """Cosemans & Frehen (2021) Salience Theory Return over trailing 20 days."""
    ret = close.pct_change(fill_method=None)
    mkt = ret.mean(axis=1)
    r_arr = ret.to_numpy(dtype=np.float64, copy=False)
    m_arr = mkt.to_numpy(dtype=np.float64, copy=False)[:, None]
    sigma = np.abs(r_arr - m_arr) / (np.abs(r_arr) + np.abs(m_arr) + 0.1)
    n_rows, n_cols = r_arr.shape
    out = np.full((n_rows, n_cols), np.nan, dtype=np.float64)
    if n_rows < window:
        return pd.DataFrame(out, index=close.index, columns=close.columns)

    wr = sliding_window_view(r_arr, window, axis=0)
    ws = sliding_window_view(sigma, window, axis=0)
    valid = np.isfinite(wr) & np.isfinite(ws)
    cnt = np.sum(valid, axis=2)

    s_safe = np.where(valid, ws, -np.inf)
    order = np.argsort(-s_safe, axis=2)
    ranks = np.empty_like(order, dtype=np.float64)
    idx_t = np.arange(order.shape[0])[:, None, None]
    idx_n = np.arange(order.shape[1])[None, :, None]
    ranks[idx_t, idx_n, order] = np.arange(1, window + 1, dtype=np.float64)[None, None, :]

    w_raw = np.where(valid, delta**ranks, 0.0)
    w_sum = np.sum(w_raw, axis=2, keepdims=True)
    with np.errstate(invalid="ignore", divide="ignore"):
        w_norm = np.where(w_sum > 1e-12, w_raw / w_sum, 0.0)
        str_ret = np.sum(w_norm * np.where(valid, wr, 0.0), axis=2)
        ew_ret = np.sum(np.where(valid, wr, 0.0), axis=2) / cnt
        out[window - 1 :] = np.where(cnt >= max(3, window // 2), str_ret - ew_ret, np.nan)
    return pd.DataFrame(out, index=close.index, columns=close.columns)


def _corwin_schultz_spread(high: pd.DataFrame, low: pd.DataFrame) -> pd.DataFrame:
    """Corwin & Schultz (2012) high-low bid-ask spread estimator (20d mean)."""
    h = high.where(high > 0.0)
    lo = low.where(low > 0.0)
    hl_ratio = np.log(_safe_div(h, lo))
    beta = hl_ratio**2 + hl_ratio.shift(1) ** 2
    h2 = np.maximum(h, h.shift(1))
    l2 = np.minimum(lo, lo.shift(1))
    gamma = np.log(_safe_div(h2, l2)) ** 2
    denom = 3.0 - 2.0 * math.sqrt(2.0)
    alpha = (np.sqrt(2.0 * beta) - np.sqrt(beta)) / denom - np.sqrt(gamma / denom)
    exp_a = np.exp(alpha.clip(lower=-10.0, upper=10.0))
    spread = (2.0 * (exp_a - 1.0) / (1.0 + exp_a)).clip(lower=0.0)
    return spread.rolling(20, min_periods=20).mean()


def _compute_core4_factors(
    close: pd.DataFrame,
    high: pd.DataFrame,
    low: pd.DataFrame,
    volume: pd.DataFrame,
    amount: pd.DataFrame,
    turnover: pd.DataFrame,
    eligible: pd.DataFrame,
    r_idx: pd.DatetimeIndex,
) -> dict[str, pd.DataFrame]:
    """Compute all 14 pure-OHLCV/turnover/amount Core-4 factors on rebalance dates."""
    dyn_lbl = _dynamic_cluster_labels(close, window=60, rebalance_step=20, n_splits=2)

    corr_cv = close.rolling(10, min_periods=10).corr(volume)
    amt20 = amount.clip(lower=0.0).rolling(20, min_periods=20).mean()
    f_llr = 0.5 * _cs_z_unmasked(-corr_cv) + 0.5 * _cs_z_unmasked(-np.log1p(amt20))

    turn_vol_10 = turnover.rolling(20, min_periods=10).std()
    f_cl_resid = -_cluster_demean(turn_vol_10, dyn_lbl)

    ret_pct = close.pct_change(fill_method=None)
    f_vpt20 = _safe_div(
        (ret_pct * volume).rolling(20, min_periods=20).sum(),
        volume.rolling(20, min_periods=20).sum(),
    )
    f_a94 = volume.rolling(10, min_periods=10).std()
    f_force = ((close - close.shift(1)) * volume).ewm(span=13, adjust=False).mean()
    f_salience = _salience_str_20d(close, window=20, delta=0.7)
    f_cs_spread = _corwin_schultz_spread(high, low)
    f_turn_vol = turnover.rolling(20, min_periods=20).std()
    vol_var = volume.rolling(20, min_periods=1).std() ** 2
    f_low_vol_var = -vol_var.rank(axis=1, pct=True)
    f_a92 = (close * volume).rolling(20, min_periods=20).std()
    f_def_amt = _safe_div(
        amount.rolling(20, min_periods=10).mean(),
        amount.rolling(60, min_periods=20).mean(),
    )
    t_std20 = turnover.rolling(20, min_periods=10).std()
    t_mean60 = turnover.rolling(60, min_periods=20).mean()
    f_turn_stab = -np.log(((t_std20 + 1e-6) / (t_mean60 + 1e-6)).clip(lower=1e-8))
    hl_log = np.log(_safe_div(high.where(high > 0.0), low.where(low > 0.0)))
    f_low_range = -hl_log.rolling(20, min_periods=10).mean()

    raw_map = {
        "llr_low_corr_amt": f_llr,
        "cl_resid_low_turn_vol": f_cl_resid,
        "vpt_windowed_20": f_vpt20,
        "alpha191_094": f_a94,
        "force_index_ma": f_force,
        "amount": amount,
        "salience_str_20d": f_salience,
        "corwin_schultz_spread": f_cs_spread,
        "turnover_volatility": f_turn_vol,
        "prod_low_volume_var": f_low_vol_var,
        "alpha191_092": f_a92,
        "defense_amount_trend": f_def_amt,
        "turn_stability_20_60": f_turn_stab,
        "low_intraday_range_20d": f_low_range,
    }
    return {
        nm: _zscore_cs(
            df.astype(np.float64).replace([np.inf, -np.inf], np.nan),
            eligible,
        ).reindex(r_idx)
        for nm, df in raw_map.items()
    }


def _compute_money_flow_composite(
    ret_d: pd.DataFrame,
    amount: pd.DataFrame,
    turnover: pd.DataFrame,
    eligible: pd.DataFrame,
    r_idx: pd.DatetimeIndex,
    elig_r: pd.DataFrame,
) -> pd.DataFrame:
    """Compute symmetrically orthogonalized 3-factor MONEY_FLOW composite."""
    amt_sum20 = amount.rolling(20, min_periods=10).sum().replace(0.0, np.nan)
    vwap_ret20 = (ret_d * amount).rolling(20, min_periods=10).sum() / amt_sum20
    ew_ret20 = ret_d.rolling(20, min_periods=10).mean()
    smart_money = -(vwap_ret20 - ew_ret20)

    turn20 = turnover.rolling(20, min_periods=10).mean()
    turn120 = turnover.rolling(120, min_periods=40).mean()
    turn_shock = -np.log((turn20 / turn120.replace(0.0, np.nan)).clip(lower=1e-4))

    up_amt = amount.where(ret_d > 0.0, 0.0).rolling(20, min_periods=10).sum()
    dn_amt = amount.where(ret_d < 0.0, 0.0).rolling(20, min_periods=10).sum()
    up_dn_asym = -((up_amt - dn_amt) / amt_sum20)

    mf_r = {
        "smart_money_vwap_20": _zscore_cs(smart_money, eligible).reindex(r_idx),
        "turnover_shock_20_120": _zscore_cs(turn_shock, eligible).reindex(r_idx),
        "up_down_vol_asym_20": _zscore_cs(up_dn_asym, eligible).reindex(r_idx),
    }
    orth = _lowdin_orthogonalize_monthly(mf_r, elig_r)
    comp = sum(orth[k] for k in MONEY_FLOW_FACTORS) / float(len(MONEY_FLOW_FACTORS))
    return _zscore_cs(comp, elig_r)


def _compute_causal_crowding(
    daily_factor: pd.DataFrame,
    turnover: pd.DataFrame,
    ret_d: pd.DataFrame,
    eligible: pd.DataFrame,
    *,
    top_quantile: float = 0.20,
    z_window: int = 126,
    crowding_threshold: float = DEFAULT_CROWDING_THRESHOLD,
    min_cross_section: int = 20,
) -> tuple[pd.Series, pd.Series]:
    """Return ``(crowding_score, is_crowded_lagged)`` strictly using past data."""
    dates = daily_factor.index
    assets = daily_factor.columns
    f_arr = daily_factor.to_numpy(dtype=np.float64, copy=False)
    act_arr = turnover.reindex(index=dates, columns=assets).to_numpy(dtype=np.float64, copy=False)
    ret_arr = ret_d.reindex(index=dates, columns=assets).to_numpy(dtype=np.float64, copy=False)
    elig_arr = eligible.reindex(index=dates, columns=assets).fillna(False).to_numpy(dtype=bool)

    t_len = len(dates)
    raw_turn_spread = np.full(t_len, np.nan, dtype=np.float64)
    raw_comove = np.full(t_len, np.nan, dtype=np.float64)
    comove_lookback = 20

    for t in range(t_len):
        mask = elig_arr[t] & np.isfinite(f_arr[t])
        if int(np.sum(mask)) < min_cross_section:
            continue
        idx = np.flatnonzero(mask)
        vals = f_arr[t, idx]
        q_hi = float(np.quantile(vals, 1.0 - top_quantile))
        q_lo = float(np.quantile(vals, top_quantile))
        top_idx = idx[vals >= q_hi]
        bot_idx = idx[vals <= q_lo]

        if top_idx.size >= 3 and bot_idx.size >= 3:
            a_top = act_arr[t, top_idx]
            a_bot = act_arr[t, bot_idx]
            a_top = a_top[np.isfinite(a_top) & (a_top > 0.0)]
            a_bot = a_bot[np.isfinite(a_bot) & (a_bot > 0.0)]
            if a_top.size >= 3 and a_bot.size >= 3:
                raw_turn_spread[t] = float(np.log(np.mean(a_top) / np.mean(a_bot)))

        if t >= comove_lookback - 1 and top_idx.size >= 4:
            sub = ret_arr[t - comove_lookback + 1 : t + 1, top_idx]
            good = np.all(np.isfinite(sub), axis=0)
            if int(np.sum(good)) >= 4:
                sub_g = sub[:, good]
                basket = np.mean(sub_g, axis=1)
                var_basket = float(np.var(basket, ddof=1))
                mean_var_i = float(np.mean(np.var(sub_g, axis=0, ddof=1)))
                if mean_var_i > 1e-12:
                    raw_comove[t] = float(np.clip(var_basket / mean_var_i, 0.0, 1.0))

    def _rolling_z(raw: np.ndarray) -> pd.Series:
        s = pd.Series(raw, index=dates)
        s_past = s.shift(1)
        min_p = min(z_window, max(20, z_window // 4))
        mu = s_past.rolling(z_window, min_periods=min_p).mean()
        sd = s_past.rolling(z_window, min_periods=min_p).std(ddof=1)
        return (s - mu) / sd.where(sd > _STD_TOL)

    turn_z = _rolling_z(raw_turn_spread)
    comove_z = _rolling_z(raw_comove)
    parts = [c for c in (turn_z, comove_z) if c.notna().any()]
    if len(parts) == 2:
        score = pd.concat(parts, axis=1).mean(axis=1).rename("crowding_score")
    elif len(parts) == 1:
        score = parts[0].rename("crowding_score")
    else:
        score = pd.Series(np.nan, index=dates, name="crowding_score")

    is_crowded_lag = (score >= crowding_threshold).shift(1, fill_value=False).rename("is_crowded_lagged")
    return score, is_crowded_lag


# ---------------------------------------------------------------------------
# 4. ModBuf45 Portfolio Constructor & PIT Industry Interval Join
# ---------------------------------------------------------------------------


def _attach_industry_pit_intervals(panel: pd.DataFrame, ind_raw: pd.DataFrame) -> pd.DataFrame:
    """Attach interval-schema ``industry_pit`` (``in_date`` / ``out_date``) strictly PIT."""
    if ind_raw.empty or "stock_code" not in ind_raw.columns or "in_date" not in ind_raw.columns:
        raise ValueError("industry_pit interval table requires stock_code and in_date")
    val_col = next(
        (c for c in ("industry_l2", "l2_name", "industry_name", "industry") if c in ind_raw.columns),
        None,
    )
    if val_col is None:
        raise ValueError("industry_pit interval table missing industry column")

    ind = ind_raw[["stock_code", "in_date", val_col]].copy()
    ind = ind.rename(columns={val_col: "industry_l2"})
    ind["stock_code"] = ind["stock_code"].astype(str)
    ind["_in_dt"] = pd.to_datetime(ind["in_date"], errors="coerce").astype("datetime64[ns]")
    if "out_date" in ind_raw.columns:
        ind["_out_dt"] = pd.to_datetime(ind_raw["out_date"], errors="coerce").astype("datetime64[ns]")
    else:
        ind["_out_dt"] = pd.Series(pd.NaT, index=ind.index, dtype="datetime64[ns]")
    ind = ind.dropna(subset=["stock_code", "_in_dt"])
    ind = (
        ind.sort_values(["stock_code", "_in_dt"], kind="mergesort")
        .drop_duplicates(subset=["stock_code", "_in_dt"], keep="last")
        .sort_values(["_in_dt", "stock_code"], kind="mergesort")
    )

    left = panel.copy()
    left["__orig_idx__"] = np.arange(len(left), dtype=np.int64)
    left["stock_code"] = left["stock_code"].astype(str)
    left["_td"] = pd.to_datetime(left["trade_date"], errors="coerce").astype("datetime64[ns]")
    if "industry_l2" in left.columns:
        left = left.drop(columns=["industry_l2"])

    valid_mask = left["stock_code"].notna() & left["_td"].notna()
    left_valid = left.loc[valid_mask].sort_values(["_td", "stock_code"], kind="mergesort")
    merged_valid = pd.merge_asof(
        left_valid,
        ind[["stock_code", "_in_dt", "_out_dt", "industry_l2"]],
        left_on="_td",
        right_on="_in_dt",
        by="stock_code",
        direction="backward",
    )
    expired = merged_valid["_out_dt"].notna() & (merged_valid["_td"] > merged_valid["_out_dt"])
    merged_valid.loc[expired, "industry_l2"] = "UNKNOWN"
    merged_valid["industry_l2"] = merged_valid["industry_l2"].fillna("UNKNOWN").astype(str)
    merged_valid = merged_valid.drop(columns=["_td", "_in_dt", "_out_dt"])

    if (~valid_mask).any():
        left_invalid = left.loc[~valid_mask].drop(columns=["_td"]).copy()
        left_invalid["industry_l2"] = "UNKNOWN"
        combined = pd.concat([merged_valid, left_invalid], ignore_index=True)
    else:
        combined = merged_valid
    combined = combined.sort_values("__orig_idx__", kind="mergesort").drop(columns=["__orig_idx__"])
    combined.index = panel.index
    return combined


def _waterfill_single_cap(
    weights: dict[str, float],
    target_sum: float,
    max_single_weight: float,
) -> dict[str, float]:
    """1-D water-fill allocating up to ``target_sum`` with per-name cap."""
    active = dict(weights)
    out: dict[str, float] = {}
    rem = max(0.0, float(target_sum))
    while active and rem > 1e-12:
        act_sum = sum(active.values())
        if act_sum <= 0.0:
            break
        scale = rem / act_sum
        viol = [s for s in sorted(active) if active[s] * scale > max_single_weight + 1e-12]
        if viol:
            for s in viol:
                out[s] = float(max_single_weight)
                rem -= float(max_single_weight)
                del active[s]
            continue
        for s in sorted(active):
            out[s] = active[s] * scale
        break
    return {s: out.get(s, 0.0) for s in sorted(weights)}


def _project_capped_weights(
    raw_w: dict[str, float],
    industry_map: dict[str, str],
    max_single_weight: float,
    ind_cap: float,
    *,
    target_sum: float = 1.0,
) -> dict[str, float]:
    """Water-filling projection enforcing hard single-name and industry caps.

    Allocates up to ``target_sum`` proportionally to positive ``raw_w`` while
    strictly satisfying ``0 <= w[s] <= max_single_weight`` and
    ``sum_{s in g} w[s] <= ind_cap``.  Any infeasible residual is left as cash
    (``sum(w.values()) < target_sum``).
    """
    if max_single_weight <= 0.0 or ind_cap <= 0.0 or target_sum <= 0.0:
        return {}
    active = {
        s: float(v)
        for s, v in sorted(raw_w.items())
        if math.isfinite(float(v)) and float(v) > 0.0
    }
    if not active:
        return {}

    fixed: dict[str, float] = {}
    fixed_ind: dict[str, float] = {}
    rem = float(target_sum)

    while active and rem > 1e-12:
        act_sum = sum(active.values())
        if act_sum <= 0.0:
            break
        scale = rem / act_sum
        cand = {s: active[s] * scale for s in sorted(active)}

        ind_active: dict[str, list[str]] = {}
        ind_capped_tot: dict[str, float] = {}
        for s in sorted(cand):
            ind = industry_map.get(s, "OTHER")
            ind_active.setdefault(ind, []).append(s)
            ind_capped_tot[ind] = ind_capped_tot.get(ind, 0.0) + min(cand[s], max_single_weight)

        # Step 1: freeze industries whose cap is strictly binding even after
        # clipping each member at max_single_weight (preserves fixed_ind <= ind_cap).
        ind_viol = [
            ind
            for ind in sorted(ind_capped_tot)
            if ind_capped_tot[ind] > max(0.0, ind_cap - fixed_ind.get(ind, 0.0)) + 1e-12
        ]
        if ind_viol:
            for ind in ind_viol:
                headroom = max(0.0, ind_cap - fixed_ind.get(ind, 0.0))
                grp = {s: active[s] for s in ind_active[ind]}
                alloc = _waterfill_single_cap(grp, headroom, max_single_weight)
                for s in ind_active[ind]:
                    w_val = alloc[s]
                    fixed[s] = w_val
                    fixed_ind[ind] = fixed_ind.get(ind, 0.0) + w_val
                    rem -= w_val
                    del active[s]
            continue

        # Step 2: no industry violates even after single-name clipping; freeze
        # individual names exceeding max_single_weight.
        single_viol = [s for s in sorted(cand) if cand[s] > max_single_weight + 1e-12]
        if single_viol:
            for s in single_viol:
                fixed[s] = float(max_single_weight)
                ind = industry_map.get(s, "OTHER")
                fixed_ind[ind] = fixed_ind.get(ind, 0.0) + float(max_single_weight)
                rem -= float(max_single_weight)
                del active[s]
            continue

        # Step 3: feasible solution reached for all remaining active symbols.
        for s in sorted(cand):
            fixed[s] = cand[s]
        break

    return {s: w for s, w in sorted(fixed.items()) if w > 1e-12}


def build_modbuf45_weights(
    scores: pd.Series,
    cur_w: dict[str, float],
    industry_map: dict[str, str],
    *,
    top_n: int = DEFAULT_TOP_N,
    hold_buf: int = DEFAULT_HOLD_BUF,
    max_single_weight: float = DEFAULT_MAX_SINGLE_WEIGHT,
    ind_cap: float = DEFAULT_IND_CAP,
    max_turnover: float = DEFAULT_MAX_TURNOVER,
) -> tuple[dict[str, float], float]:
    """Construct equal-weight buffered portfolio with hard single/sector/turnover caps."""
    sc = scores.dropna()
    if sc.empty:
        return {}, 0.0
    eligible_set = set(sc.index)
    cur_elig = {s: float(w) for s, w in sorted(cur_w.items()) if s in eligible_set and float(w) > 0.0}
    eff_top_n = min(top_n, len(sc))

    rk = sc.rank(ascending=False, method="first")
    kept = sorted(
        (s for s in cur_elig if s in rk.index and float(rk[s]) <= hold_buf),
        key=lambda s: (float(rk[s]), str(s)),
    )
    cands = [s for s in sc.sort_values(ascending=False, kind="mergesort").index if s not in set(kept)]
    ordered_pool = kept + cands

    selected: list[str] = []
    ind_counts: dict[str, int] = {}
    max_per_ind = max(1, math.floor(eff_top_n * ind_cap))
    for s in ordered_pool:
        if len(selected) >= eff_top_n:
            break
        ind = industry_map.get(s, "OTHER")
        if ind_counts.get(ind, 0) < max_per_ind:
            selected.append(s)
            ind_counts[ind] = ind_counts.get(ind, 0) + 1
    if len(selected) < eff_top_n:
        selected_set = set(selected)
        for s in ordered_pool:
            if s not in selected_set:
                selected.append(s)
                selected_set.add(s)
                if len(selected) >= eff_top_n:
                    break

    w_eq = 1.0 / float(len(selected))
    raw_tgt = {s: w_eq for s in selected}
    tgt_w = _project_capped_weights(
        raw_tgt,
        industry_map,
        max_single_weight,
        ind_cap,
        target_sum=1.0,
    )

    if cur_elig and max_turnover < 1.0:
        blend_syms = sorted(set(cur_elig) | set(tgt_w))
        raw_to = 0.5 * sum(abs(tgt_w.get(s, 0.0) - cur_elig.get(s, 0.0)) for s in blend_syms)
        if raw_to > max_turnover and raw_to > 1e-9:
            blend = max_turnover / raw_to
            new_w = {
                s: (1.0 - blend) * cur_elig.get(s, 0.0) + blend * tgt_w.get(s, 0.0)
                for s in blend_syms
            }
            new_w = {s: w for s, w in new_w.items() if w > 1e-6}
            tgt_w = _project_capped_weights(
                new_w,
                industry_map,
                max_single_weight,
                ind_cap,
                target_sum=1.0,
            )

    all_syms = sorted(set(cur_w) | set(tgt_w))
    actual_to = 0.5 * sum(abs(tgt_w.get(s, 0.0) - cur_w.get(s, 0.0)) for s in all_syms)
    return tgt_w, float(actual_to)


# ---------------------------------------------------------------------------
# 5. SAA Strategy Builder Entrypoint
# ---------------------------------------------------------------------------


def build_stratified_multifactor_v8b(
    root: Path,
    start: str,
    end: str | None = None,
    *,
    data_provider: MarketDataProvider,
    top_n: int = DEFAULT_TOP_N,
    hold_buf: int = DEFAULT_HOLD_BUF,
    hold_days: int = HOLD_DAYS,
    adv_min: float = DEFAULT_ADV_MIN,
    ind_cap: float = DEFAULT_IND_CAP,
    max_single_weight: float = DEFAULT_MAX_SINGLE_WEIGHT,
    max_turnover: float = DEFAULT_MAX_TURNOVER,
    mf_weight: float = DEFAULT_MF_WEIGHT,
    overlay_mode: OverlayMode = "crowd_brake",
    crowding_threshold: float = DEFAULT_CROWDING_THRESHOLD,
    crowding_equity_weight: float = DEFAULT_CROWDING_EQUITY_WEIGHT,
    rebalance: str = "monthly",
    min_names: int = DEFAULT_MIN_NAMES,
    **kwargs: Any,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build SAA-compliant signals and daily observations for ``stratified_multifactor_v8b``."""
    del root, kwargs

    panel, request = load_price_panel(
        data_provider,
        start,
        end,
        stock_codes=None,
        lookback_days=420,
        require_basics=True,
    )
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    required = {"stock_code", "trade_date", "close", "amount_cny"}
    missing = required.difference(panel.columns)
    if missing:
        raise ValueError(f"stock_daily columns {sorted(missing)} are required")

    active_mask = (
        (pd.to_numeric(panel["close"], errors="coerce") > 0)
        & (pd.to_numeric(panel["amount_cny"], errors="coerce") > 0)
    )
    panel = panel.loc[active_mask].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    panel = mark_tradable_flags(panel, data_provider)

    ind_probe = data_provider.read("industry_pit", DataRequest.build(end=request.end))
    if (
        ind_probe is not None
        and not ind_probe.empty
        and "trade_date" not in ind_probe.columns
        and "in_date" in ind_probe.columns
    ):
        panel = _attach_industry_pit_intervals(panel, ind_probe)
    else:
        panel = with_industry(panel, data_provider, request)
        if "industry_l2" not in panel.columns:
            for cand_col in ("l2_name", "industry_name", "industry"):
                if cand_col in panel.columns:
                    panel["industry_l2"] = panel[cand_col]
                    break
        if "industry_l2" not in panel.columns:
            raise ValueError("industry_pit did not produce an industry column")

    panel["trade_date"] = pd.to_datetime(panel["trade_date"])
    panel = panel.sort_values(["trade_date", "stock_code"], kind="mergesort").drop_duplicates(
        subset=["trade_date", "stock_code"], keep="last"
    )

    use_adj = False
    if "qfq_close" in panel.columns:
        close_col = "qfq_close"
    else:
        panel = attach_adjusted_close(panel)
        close_col = "adj_close" if "adj_close" in panel.columns else "close"
        use_adj = close_col == "adj_close" and "close" in panel.columns
    close_w = panel.pivot(index="trade_date", columns="stock_code", values=close_col).sort_index().astype(np.float64)

    def _piv(col_candidates: tuple[str, ...], fallback: pd.DataFrame | None = None) -> pd.DataFrame:
        for col in col_candidates:
            if col in panel.columns:
                return (
                    panel.pivot(index="trade_date", columns="stock_code", values=col)
                    .reindex_like(close_w)
                    .astype(np.float64)
                )
        if fallback is not None:
            return fallback.copy()
        return pd.DataFrame(np.nan, index=close_w.index, columns=close_w.columns)

    if use_adj:
        raw_close_w = _piv(("close",))
        adj_ratio = _safe_div(close_w, raw_close_w)
        high_w = (
            _piv(("qfq_high",))
            if "qfq_high" in panel.columns
            else _piv(("high",), fallback=raw_close_w) * adj_ratio
        )
        low_w = (
            _piv(("qfq_low",))
            if "qfq_low" in panel.columns
            else _piv(("low",), fallback=raw_close_w) * adj_ratio
        )
    else:
        high_w = _piv(("qfq_high", "high"), fallback=close_w)
        low_w = _piv(("qfq_low", "low"), fallback=close_w)
    amt_w = _piv(("amount_cny", "amount"))
    vol_w = _piv(("volume_shares", "volume", "vol"), fallback=_safe_div(amt_w, close_w))
    to_w = _piv(("turnover_rate_f_pct", "turnover_rate", "turnover_ratio", "turnover_rate_f"))
    mv_w = _piv(("circ_mv_cny", "circ_mv", "total_mv_cny", "total_mv", "market_cap"))

    ret_w = close_w.pct_change(fill_method=None)
    adv20_w = amt_w.rolling(20, min_periods=10).mean()

    excl_b = (
        panel["excluded_board"].fillna(False).astype(bool)
        if "excluded_board" in panel.columns
        else pd.Series(False, index=panel.index)
    )
    st_f = (
        panel["is_st"].fillna(False).astype(bool)
        if "is_st" in panel.columns
        else pd.Series(False, index=panel.index)
    )
    panel["_is_tradable"] = (~excl_b) & (~st_f) & (panel[close_col].fillna(0.0) > 0.0)
    tradable_w = (
        panel.pivot(index="trade_date", columns="stock_code", values="_is_tradable")
        .reindex_like(close_w)
        .fillna(False)
        .astype(bool)
    )
    eligible_w = tradable_w & close_w.notna() & (vol_w > 0.0) & (adv20_w >= adv_min)
    ind_w = (
        panel.pivot(index="trade_date", columns="stock_code", values="industry_l2")
        .reindex_like(close_w)
        .ffill()
        .fillna("UNKNOWN")
    )

    all_dates = close_w.index
    r_mask = rebalance_dates(pd.Series(all_dates), rebalance)
    r_idx = pd.DatetimeIndex(
        [pd.Timestamp(d) for d, keep in zip(all_dates, r_mask.to_numpy(dtype=bool)) if keep]
    )
    if len(r_idx) == 0:
        return pd.DataFrame(), pd.DataFrame()

    # Core-4 stratified masks (strictly causal cross-sectional median splits)
    vol20 = ret_w.rolling(20, min_periods=10).std()
    mom60 = close_w / close_w.shift(60) - 1.0
    mkt_ret = ret_w.where(eligible_w).mean(axis=1)
    beta60 = ret_w.rolling(60, min_periods=30).cov(mkt_ret).div(
        mkt_ret.rolling(60, min_periods=30).var().replace(0.0, np.nan), axis=0
    )

    def _split_med(metric: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
        w = metric.where(eligible_w)
        med = w.median(axis=1)
        return (eligible_w & w.ge(med, axis=0)).fillna(False), (
            eligible_w & w.lt(med, axis=0)
        ).fillna(False)

    pools_daily = {
        "cap_small": _split_med(mv_w)[1],
        "vol_high": _split_med(vol20)[0],
        "beta_high": _split_med(beta60)[0],
        "comp_highvol_momup": _split_med(
            vol20.where(eligible_w).rank(axis=1, pct=True)
            + mom60.where(eligible_w).rank(axis=1, pct=True)
        )[0],
    }

    elig_r = eligible_w.reindex(r_idx).fillna(False)
    f_z_r = _compute_core4_factors(
        close_w, high_w, low_w, vol_w, amt_w, to_w, eligible_w, r_idx
    )
    mf_comp_r = _compute_money_flow_composite(
        ret_w, amt_w, to_w, eligible_w, r_idx, elig_r
    )

    # Strictly causal realized monthly forward returns for lag>=1 pool IC attribution
    c_r = close_w.reindex(r_idx)
    fwd_r = c_r.shift(-1) / c_r - 1.0
    fwd_arr = fwd_r.to_numpy(dtype=np.float64)
    elig_ic_r = elig_r & fwd_r.notna()

    pool_names = list(CORE4_POOL_FACTORS.keys())
    pool_scores_r: dict[str, pd.DataFrame] = {}
    pool_ic_r: dict[str, pd.Series] = {}

    for p in pool_names:
        specs = CORE4_POOL_FACTORS[p]
        raw_c = sum(f_z_r[nm] * sgn for nm, sgn in specs) / float(len(specs))
        p_score_r = pools_daily[p].reindex(r_idx).fillna(False) & elig_r
        sc = _zscore_cs(raw_c.where(p_score_r), p_score_r)
        pool_scores_r[p] = sc

        p_ic_r = pools_daily[p].reindex(r_idx).fillna(False) & elig_ic_r
        pool_ic_r[p] = pd.Series(
            _fast_rank_ic_series(
                sc.to_numpy(dtype=np.float64),
                fwd_arr,
                p_ic_r.to_numpy(dtype=bool),
                min_obs=10,
            ),
            index=r_idx,
        )

    ic_df = pd.DataFrame({p: pool_ic_r[p] for p in pool_names})
    w_pool = _shrunk_ir_weights(
        ic_df,
        expanding_weight=0.75,
        rolling_window=12,
        min_periods=6,
        ema_alpha=0.25,
        max_weight=0.40,
        min_weight=0.05,
        lag=1,
    )

    score_r = pd.DataFrame(0.0, index=r_idx, columns=close_w.columns)
    for p in pool_names:
        score_r = score_r.add(
            pool_scores_r[p].fillna(0.0).mul(w_pool[p], axis=0), fill_value=0.0
        )
    score_r = _zscore_cs(score_r, elig_r)
    if mf_weight > 0.0:
        score_r = _zscore_cs(
            (1.0 - mf_weight) * score_r + mf_weight * mf_comp_r.fillna(0.0),
            elig_r,
        )

    # Strictly causal daily crowding monitor & optional MA60 regime
    score_daily = score_r.reindex(all_dates, method="ffill")
    crowd_score, crowd_flag_lag = _compute_causal_crowding(
        score_daily,
        to_w,
        ret_w,
        eligible_w,
        top_quantile=0.20,
        z_window=126,
        crowding_threshold=crowding_threshold,
    )

    if overlay_mode == "all_weather_ma60":
        mkt_eq = (1.0 + mkt_ret.fillna(0.0)).cumprod()
        mkt_ma60 = mkt_eq.rolling(60, min_periods=60).mean()
        bear_lag = (mkt_eq < mkt_ma60).shift(1, fill_value=False)
    else:
        bear_lag = pd.Series(False, index=all_dates)

    sig_start = pd.Timestamp(start)
    sig_end = pd.Timestamp(end) if end else pd.Timestamp(all_dates[-1])
    date_to_pos = {d: i for i, d in enumerate(all_dates)}

    cur_w: dict[str, float] = {}
    selected_rows: list[dict[str, Any]] = []

    for dt in r_idx:
        if date_to_pos[dt] < 60:
            continue
        elig_row = elig_r.loc[dt]
        sc_row = score_r.loc[dt].where(elig_row).dropna()
        if len(sc_row) < min_names:
            continue

        ind_map = {str(s): str(ind_w.loc[dt, s]) for s in sc_row.index}
        new_w, _ = build_modbuf45_weights(
            sc_row,
            cur_w,
            ind_map,
            top_n=top_n,
            hold_buf=hold_buf,
            max_single_weight=max_single_weight,
            ind_cap=ind_cap,
            max_turnover=max_turnover,
        )
        if not new_w:
            continue
        cur_w = new_w

        is_crowded = bool(crowd_flag_lag.loc[dt])
        c_val = float(crowd_score.loc[dt]) if np.isfinite(crowd_score.loc[dt]) else 0.0
        if overlay_mode == "pure_long":
            eq_exp = 1.0
        elif overlay_mode == "crowd_brake":
            eq_exp = float(crowding_equity_weight) if is_crowded else 1.0
        else:
            eq_exp = 0.40 if bool(bear_lag.loc[dt]) else 1.0
            if is_crowded:
                eq_exp = max(0.20, eq_exp - 0.20)

        if dt >= sig_start and dt <= sig_end:
            for sym, w_val in sorted(new_w.items(), key=lambda kv: (-kv[1], kv[0])):
                selected_rows.append(
                    {
                        "trade_date": dt,
                        "stock_code": sym,
                        "score": float(sc_row.get(sym, 0.0)),
                        "raw_weight": float(w_val * eq_exp),
                        "crowding_score": c_val,
                        "is_crowded": int(is_crowded),
                        "equity_exposure": eq_exp,
                        "engine": f"v8b_c4_mod45_{overlay_mode}",
                    }
                )

    if not selected_rows:
        return pd.DataFrame(), pd.DataFrame()

    selected = pd.DataFrame(selected_rows)
    signals, meta = emit_signals(
        selected,
        strategy_id=STRATEGY_ID,
        version=STRATEGY_VERSION,
        hold_days=hold_days,
        signal_type="portfolio_candidate",
        source_artifact=STRATEGY_ID,
        defect_tags="static_st",
        beta_tag="all_a_liq30m_stratified",
        alpha_tag=f"v8b_c4_mod45_{overlay_mode}",
        provider=data_provider,
        datasets=["stock_daily", "daily_basic", "industry_pit", "stock_basic"],
        daily_columns={
            "engine": "engine",
            "crowding_score": "crowding_score",
            "is_crowded": "is_crowded",
            "equity_exposure": "equity_exposure",
        },
    )
    if not signals.empty and "raw_weight" in selected.columns:
        w_df = selected[["trade_date", "stock_code", "raw_weight"]].copy()
        w_df["signal_date"] = pd.to_datetime(w_df["trade_date"]).dt.strftime("%Y-%m-%d")
        sig_key = pd.to_datetime(signals["signal_date"]).dt.strftime("%Y-%m-%d")
        w_lookup = w_df.set_index(["signal_date", "stock_code"])["raw_weight"]
        mapped = pd.Series(
            [w_lookup.get((d, s), np.nan) for d, s in zip(sig_key, signals["stock_code"])],
            index=signals.index,
            dtype=float,
        )
        valid_m = mapped.notna() & (mapped > 0.0)
        if valid_m.any():
            signals = signals.copy()
            signals.loc[valid_m, "target_weight"] = mapped.loc[valid_m]
    if not signals.empty:
        signals = signals.copy()
        signals["tranche_divisor"] = 1
    return signals, meta


__all__ = [
    "CORE4_POOL_FACTORS",
    "DEFAULT_ADV_MIN",
    "DEFAULT_CROWDING_EQUITY_WEIGHT",
    "DEFAULT_CROWDING_THRESHOLD",
    "DEFAULT_HOLD_BUF",
    "DEFAULT_IND_CAP",
    "DEFAULT_MAX_SINGLE_WEIGHT",
    "DEFAULT_MAX_TURNOVER",
    "DEFAULT_MF_WEIGHT",
    "DEFAULT_TOP_N",
    "FAMILY",
    "HOLD_DAYS",
    "MONEY_FLOW_FACTORS",
    "STRATEGY_ID",
    "STRATEGY_VERSION",
    "build_modbuf45_weights",
    "build_stratified_multifactor_v8b",
]
