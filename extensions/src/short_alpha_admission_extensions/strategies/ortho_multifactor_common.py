"""Industrial-grade strictly causal multi-factor preprocessing & portfolio construction
shared by Track A (slow defensive structure + cashflow) and Track B (mid-freq PV/val).

Design invariants (SAA-compliant):
- Strictly causal: date T signals depend ONLY on data with timestamp <= T.
- Never reads future returns, deducts costs, or computes PnL.
- Supports clean ablations across neutralization (raw / industry / dual),
  combination (equal / corr_penalized), weighting (equal / inv_vol / score_tilt),
  SW-L1 industry cap, and Top-N / Exit-K causal rank buffers.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def wide_panel(panel: pd.DataFrame, column: str) -> pd.DataFrame:
    if column not in panel.columns:
        return pd.DataFrame()
    return (
        panel.pivot_table(
            index="trade_date",
            columns="stock_code",
            values=column,
            aggfunc="last",
        )
        .sort_index()
        .apply(pd.to_numeric, errors="coerce")
    )


def winsorize_mad(s: pd.Series, n_mad: float = 3.5) -> pd.Series:
    valid = s.dropna()
    if len(valid) < 10:
        return s
    med = float(valid.median())
    mad = float((valid - med).abs().median())
    if mad < 1e-12:
        return s
    lo = med - n_mad * 1.4826 * mad
    hi = med + n_mad * 1.4826 * mad
    return s.clip(lower=lo, upper=hi)


def neutralize_cross_section(
    y: pd.Series,
    *,
    industry: pd.Series | None = None,
    log_mv: pd.Series | None = None,
    mode: str = "dual",
    min_ind_size: int = 5,
) -> pd.Series:
    """Cross-sectional MAD winsorization + optional industry/log_mv OLS neutralization + Z-score."""
    out = pd.Series(np.nan, index=y.index, dtype=float)
    valid_mask = y.notna() & np.isfinite(y)
    if int(valid_mask.sum()) < 15:
        return out

    yw = winsorize_mad(y.loc[valid_mask])

    if mode == "raw" or (industry is None and log_mv is None):
        sd = float(yw.std(ddof=0))
        if sd > 1e-12:
            out.loc[yw.index] = ((yw - float(yw.mean())) / sd).clip(-3.0, 3.0)
        return out

    df = pd.DataFrame({"y": yw})
    use_ind = False
    if industry is not None:
        ind_s = industry.reindex(yw.index).fillna("其他").astype(str)
        counts = ind_s.value_counts()
        small_inds = set(counts.loc[counts < min_ind_size].index)
        if small_inds:
            ind_s = ind_s.where(~ind_s.isin(small_inds), "其他")
        if ind_s.nunique() >= 2:
            df["ind"] = ind_s
            use_ind = True

    use_mv = False
    if mode == "dual" and log_mv is not None:
        mv_s = pd.to_numeric(log_mv.reindex(yw.index), errors="coerce")
        if int(mv_s.notna().sum()) >= 15:
            df["mv"] = mv_s
            df = df.dropna(subset=["mv"])
            use_mv = True

    if len(df) < 15:
        sd = float(yw.std(ddof=0))
        if sd > 1e-12:
            out.loc[yw.index] = ((yw - float(yw.mean())) / sd).clip(-3.0, 3.0)
        return out

    cols = []
    if use_ind:
        dummies = pd.get_dummies(df["ind"], drop_first=False).astype(float).to_numpy()
        cols.append(dummies)
    else:
        cols.append(np.ones((len(df), 1), dtype=float))

    if use_mv:
        mv_arr = df["mv"].to_numpy(dtype=float)
        mv_sd = float(np.std(mv_arr))
        if mv_sd > 1e-12:
            cols.append(((mv_arr - float(np.mean(mv_arr))) / mv_sd).reshape(-1, 1))

    X = np.hstack(cols)
    yv = df["y"].to_numpy(dtype=float)
    beta, _, _, _ = np.linalg.lstsq(X, yv, rcond=None)
    resid = yv - X @ beta
    sd = float(np.std(resid))
    if sd > 1e-12:
        z = np.clip((resid - float(np.mean(resid))) / sd, -3.0, 3.0)
        out.loc[df.index] = z
    return out


def combine_cross_section(
    factor_frame: pd.DataFrame,
    *,
    method: str = "equal",
    min_pillars: int = 3,
    penalty_strength: float = 0.5,
) -> pd.Series:
    """Combine standardized factor columns (higher = better) into a single composite score."""
    if factor_frame.empty:
        return pd.Series(dtype=float)
    valid_cnt = factor_frame.notna().sum(axis=1)
    if method == "corr_penalized" and factor_frame.shape[1] >= 2:
        corr = factor_frame.corr().abs().fillna(0.0)
        # Penalize each factor by its average absolute correlation with other factors
        weights = {}
        cols = list(factor_frame.columns)
        for c in cols:
            others = [o for o in cols if o != c]
            avg_c = float(corr.loc[c, others].mean()) if others else 0.0
            weights[c] = max(0.25, 1.0 - penalty_strength * avg_c)
        w_s = pd.Series(weights)
        w_s = w_s / w_s.sum()
        # Weighted average across available non-null pillars per stock
        num = factor_frame.mul(w_s, axis=1).sum(axis=1, min_count=1)
        den = factor_frame.notna().astype(float).mul(w_s, axis=1).sum(axis=1)
        comp = num / den.replace(0.0, np.nan)
        return comp.where(valid_cnt >= min_pillars)

    # Default: equal-weight average across available pillars
    return factor_frame.mean(axis=1).where(valid_cnt >= min_pillars)


def select_buffered_with_industry_cap(
    scores: pd.Series,
    held: set[str],
    *,
    industry: pd.Series | None = None,
    vol_20: pd.Series | None = None,
    overlay_scores: pd.Series | None = None,
    top_n: int = 20,
    exit_rank: int = 50,
    min_names: int = 5,
    max_industry_weight: float = 0.20,
    max_single_weight: float = 0.08,
    weight_scheme: str = "equal",
) -> tuple[list[str], pd.Series, pd.Series]:
    """Strictly causal Top-N / Exit-K rank buffer + SW-L1 industry cap + weighting."""
    clean = scores.dropna()
    if len(clean) < min_names:
        return [], pd.Series(dtype=float), pd.Series(dtype=float)

    ranked_df = (
        clean.rename("score")
        .reset_index()
        .rename(columns={clean.index.name or "index": "stock_code"})
        .sort_values(["score", "stock_code"], ascending=[False, True])
        .reset_index(drop=True)
    )
    ranked_df["rank"] = np.arange(1, len(ranked_df) + 1)
    effective_exit = max(int(exit_rank), int(top_n))

    # Optional Component C fast-cycle entry overlay: re-rank ONLY non-held candidates
    # inside Top (2 * top_n) by blending 70% primary + 30% fast overlay, zero extra churn on held.
    if overlay_scores is not None and not overlay_scores.dropna().empty:
        ov = overlay_scores.reindex(ranked_df["stock_code"]).to_numpy(dtype=float)
        ov_valid = np.isfinite(ov)
        if int(ov_valid.sum()) >= min_names:
            ov_s = pd.Series(ov, index=ranked_df.index)
            ov_rank = ov_s.rank(pct=True).fillna(0.5)
            pri_rank = ranked_df["score"].rank(pct=True)
            # Only apply inside candidate pool (rank <= 2*top_n)
            in_cand = ranked_df["rank"] <= (2 * top_n)
            ranked_df["entry_score"] = np.where(
                in_cand, 0.70 * pri_rank + 0.30 * ov_rank, pri_rank - 1.0
            )
        else:
            ranked_df["entry_score"] = ranked_df["score"]
    else:
        ranked_df["entry_score"] = ranked_df["score"]

    ind_map = industry.fillna("其他").astype(str).to_dict() if industry is not None else {}
    max_per_ind = max(1, int(np.floor(max_industry_weight * top_n + 1e-9))) if max_industry_weight < 1.0 else top_n

    ind_counts: dict[str, int] = {}
    chosen_codes: list[str] = []

    def _can_add(code: str) -> bool:
        if not ind_map:
            return True
        ind = ind_map.get(code, "其他")
        return ind_counts.get(ind, 0) < max_per_ind

    def _add(code: str) -> None:
        chosen_codes.append(code)
        if ind_map:
            ind = ind_map.get(code, "其他")
            ind_counts[ind] = ind_counts.get(ind, 0) + 1

    # 1. Retain incumbents within Exit-K band (respecting industry cap)
    incumbents = ranked_df.loc[
        ranked_df["stock_code"].isin(held) & (ranked_df["rank"] <= effective_exit)
    ]
    for code in incumbents["stock_code"].tolist():
        if len(chosen_codes) >= top_n:
            break
        if _can_add(code):
            _add(code)

    # 2. Fill remaining slots from non-held candidates sorted by entry_score
    chosen_set = set(chosen_codes)
    candidates = ranked_df.loc[~ranked_df["stock_code"].isin(chosen_set)].sort_values(
        ["entry_score", "stock_code"], ascending=[False, True]
    )
    for code in candidates["stock_code"].tolist():
        if len(chosen_codes) >= top_n:
            break
        if _can_add(code):
            _add(code)

    # Fallback if strict industry cap left fewer than min_names
    if len(chosen_codes) < min_names:
        for code in candidates["stock_code"].tolist():
            if len(chosen_codes) >= top_n:
                break
            if code not in chosen_codes:
                chosen_codes.append(code)

    if len(chosen_codes) < min_names:
        return [], pd.Series(dtype=float), pd.Series(dtype=float)

    chosen_scores = clean.reindex(chosen_codes)

    # 3. Compute weights according to weight_scheme
    if weight_scheme == "inv_vol" and vol_20 is not None:
        v = pd.to_numeric(vol_20.reindex(chosen_codes), errors="coerce")
        med_v = float(v.median()) if v.notna().any() else 0.02
        v = v.fillna(med_v).clip(lower=0.005)
        raw_w = 1.0 / v
    elif weight_scheme == "score_tilt":
        r = chosen_scores.rank(pct=True, method="average").fillna(0.5)
        raw_w = 0.5 + r
    else:
        raw_w = pd.Series(1.0, index=chosen_codes, dtype=float)

    w = raw_w / float(raw_w.sum())
    # Iterative single-name cap projection
    if max_single_weight < 1.0 and max_single_weight * len(w) >= 1.0:
        for _ in range(5):
            over = w > max_single_weight
            if not over.any():
                break
            excess = float((w.loc[over] - max_single_weight).sum())
            w.loc[over] = max_single_weight
            under = ~over
            if under.any() and float(w.loc[under].sum()) > 0:
                w.loc[under] += excess * (w.loc[under] / float(w.loc[under].sum()))
        w = w / float(w.sum())

    return chosen_codes, chosen_scores, w
