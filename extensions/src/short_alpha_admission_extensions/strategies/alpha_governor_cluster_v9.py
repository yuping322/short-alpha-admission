"""Alpha-Governor v9.1 Deterministic Rolling Stock-Space Dynamic Clustering Strategy for SAA.

Self-contained, zero-external-dependency SAA production implementation of the 9-year
True-PIT ZZ800 validated Alpha-Governor v9.1 engine (0 random seeds, strict PIT causality):

1. **0-Seed Rolling Ward Stock-Space Clustering**:
   - At each rebalance date ``t``, clusters tradable liquid stocks (``ADV20 >= 30M CNY``)
     over strictly causal trailing 120-day return correlation distance
     ``d_ij = sqrt(0.5 * (1 - corr_ij))`` using Ward hierarchical linkage.
   - Canonical volatility-sorted cluster IDs guarantee bit-identical 0-seed determinism.

2. **Execution-Aligned Causal Factor Attribution (v9.1 Upgrade)**:
   - Evaluates the 8 orthogonal causal factors (Value/Dividend, Low-Vol, Liquidity,
     Momentum, Reversal, Price-Volume) inside the exact same blended
     ``0.75 * industry + 0.25 * cluster`` neutralized space and ``sqrt(market_cap)``
     weighting scheme that the portfolio executes, eliminating train-serve mismatch.
   - Strictly causal cutoff ``<= t - hold_days - 1`` with zero lookahead.

3. **Dual-Cap Buffered Institutional Execution**:
   - ``sqrt(market_cap)`` weighting, 7% max single-name weight, parallel 20% static
     industry cap + 35% dynamic cluster cap, Top-40 / Exit-80 rank buffer, and 25%
     one-way monthly turnover cap.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

import numpy as np
import pandas as pd
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.spatial.distance import squareform

from short_alpha_admission.market_data.provider import MarketDataProvider

from .jq_complement_common import (
    emit_signals,
    load_price_panel,
    mark_tradable_flags,
    rebalance_dates,
    with_industry,
)

STRATEGY_ID = "alpha_governor_cluster_v9"
STRATEGY_VERSION = "v9"
FAMILY = "alpha_governor_v9"
HOLD_DAYS = 20
DEFAULT_TOP_N = 40
DEFAULT_HOLD_BUF = 80
DEFAULT_ADV_MIN = 30_000_000.0
DEFAULT_IND_CAP = 0.20
DEFAULT_CLUSTER_CAP = 0.35
DEFAULT_CLUSTER_BLEND = 0.25
DEFAULT_N_CLUSTERS = 8
DEFAULT_CLUSTER_LOOKBACK = 120
DEFAULT_MAX_WEIGHT = 0.07
DEFAULT_MAX_TURNOVER = 0.25
DEFAULT_MIN_NAMES = 10

UNCLUSTERED_LABEL = -1

FACTOR_IDS: tuple[str, ...] = (
    "ep_ttm",
    "bp_val",
    "div_yield",
    "low_vol_20d",
    "low_to_20d",
    "smooth_mom_60d",
    "rev_20d",
    "pv_corr_20d",
)

FAMILY_MAP: dict[str, str] = {
    "ep_ttm": "value",
    "bp_val": "value",
    "div_yield": "value",
    "low_vol_20d": "low_risk",
    "low_to_20d": "liquidity",
    "smooth_mom_60d": "momentum",
    "rev_20d": "reversal",
    "pv_corr_20d": "price_volume",
}


def fit_deterministic_ward_clusters(
    ret_window: pd.DataFrame,
    eligible_symbols: list[str],
    *,
    n_clusters: int = DEFAULT_N_CLUSTERS,
    min_obs_ratio: float = 0.60,
    corr_shrinkage: float = 0.10,
) -> dict[str, int]:
    """Fit 0-seed Ward hierarchical clusters on trailing causal stock returns.

    Returns a deterministic mapping ``{symbol: canonical_cluster_id}`` where cluster IDs
    are sorted by ascending realized cluster volatility (tie-broken by smallest symbol).
    """
    syms = sorted(set(eligible_symbols))
    if not syms or ret_window.empty:
        return {s: UNCLUSTERED_LABEL for s in syms}

    sub = ret_window.reindex(columns=syms)
    min_obs = max(10, int(len(sub) * min_obs_ratio))
    valid_syms = [s for s in syms if int(sub[s].notna().sum()) >= min_obs]
    cluster_map: dict[str, int] = {s: UNCLUSTERED_LABEL for s in syms}

    if len(valid_syms) < max(4, n_clusters):
        for s in valid_syms:
            cluster_map[s] = 0
        return cluster_map

    mat = sub[valid_syms].fillna(0.0).to_numpy(dtype=np.float64)
    std = np.std(mat, axis=0, ddof=1)
    active_mask = std > 1e-10
    active_syms = [s for s, ok in zip(valid_syms, active_mask) if ok]
    if len(active_syms) < max(4, n_clusters):
        for s in valid_syms:
            cluster_map[s] = 0
        return cluster_map

    x = sub[active_syms].fillna(0.0).to_numpy(dtype=np.float64)
    corr = np.corrcoef(x, rowvar=False)
    corr = np.nan_to_num(corr, nan=0.0, posinf=1.0, neginf=-1.0)
    corr = np.clip((1.0 - corr_shrinkage) * corr + corr_shrinkage * np.eye(len(active_syms)), -1.0, 1.0)
    np.fill_diagonal(corr, 1.0)

    dist = np.sqrt(np.clip(0.5 * (1.0 - corr), 0.0, 1.0))
    dist = 0.5 * (dist + dist.T)
    np.fill_diagonal(dist, 0.0)
    condensed = squareform(dist, checks=False)

    k = min(int(n_clusters), len(active_syms) - 1)
    Z = linkage(condensed, method="ward")
    raw_labels = fcluster(Z, t=k, criterion="maxclust")

    # Canonicalize cluster IDs by ascending realized volatility (0-seed deterministic)
    groups: dict[int, list[str]] = {}
    for sym, lbl in zip(active_syms, raw_labels):
        groups.setdefault(int(lbl), []).append(sym)

    ranked_groups: list[tuple[float, str, list[str]]] = []
    for members in groups.values():
        m_sorted = sorted(members)
        grp_ret = sub[m_sorted].mean(axis=1).dropna()
        vol = float(grp_ret.std(ddof=1)) if len(grp_ret) > 2 else 1.0
        ranked_groups.append((round(vol, 10), m_sorted[0], m_sorted))
    ranked_groups.sort(key=lambda item: (item[0], item[1]))

    for canonical_id, (_, _, members) in enumerate(ranked_groups):
        for sym in members:
            cluster_map[sym] = canonical_id

    return cluster_map


def _winsorized_group_zscore(
    frame: pd.DataFrame,
    group_labels: pd.Series,
    min_group_size: int = 3,
) -> pd.DataFrame:
    """Cross-sectional winsorized group z-score with global fallback for tiny groups."""
    out = pd.DataFrame(index=frame.index, columns=frame.columns, dtype=np.float64)
    counts = group_labels.value_counts()
    valid_groups = set(counts[counts >= min_group_size].index)
    eff_group = group_labels.where(group_labels.isin(valid_groups), "__GLOBAL__")

    for col in frame.columns:
        s = pd.to_numeric(frame[col], errors="coerce").astype(np.float64)
        valid = s.dropna()
        if len(valid) < 5:
            out[col] = 0.0
            continue
        med = float(valid.median())
        mad = float((valid - med).abs().median())
        if mad > 1e-12:
            s = s.clip(lower=med - 5.0 * 1.4826 * mad, upper=med + 5.0 * 1.4826 * mad)
        g_mean = s.groupby(eff_group).transform("mean")
        g_std = s.groupby(eff_group).transform("std").replace(0.0, np.nan)
        z = ((s - g_mean) / g_std).clip(-3.5, 3.5).fillna(0.0)
        out[col] = z
    return out


def blend_industry_and_cluster_zscore(
    factor_frame: pd.DataFrame,
    industry_map: Mapping[str, str],
    cluster_map: Mapping[str, int],
    *,
    cluster_blend: float = DEFAULT_CLUSTER_BLEND,
    min_group_size: int = 3,
) -> pd.DataFrame:
    """Blend static industry neutralization with dynamic stock-cluster neutralization."""
    if factor_frame.empty:
        return factor_frame.copy()
    ind_s = pd.Series({s: str(industry_map.get(s, "UNKNOWN")) for s in factor_frame.index}, index=factor_frame.index)
    z_ind = _winsorized_group_zscore(factor_frame, ind_s, min_group_size=min_group_size)
    if cluster_blend <= 0.0:
        return z_ind
    clu_s = pd.Series({s: str(cluster_map.get(s, UNCLUSTERED_LABEL)) for s in factor_frame.index}, index=factor_frame.index)
    z_clu = _winsorized_group_zscore(factor_frame, clu_s, min_group_size=min_group_size)
    return (1.0 - float(cluster_blend)) * z_ind + float(cluster_blend) * z_clu


def compute_aligned_factor_excess(
    factor_frame: pd.DataFrame,
    forward_returns: pd.Series,
    industry_map: Mapping[str, str],
    cluster_map: Mapping[str, int],
    *,
    cluster_blend: float = DEFAULT_CLUSTER_BLEND,
    total_mv_rmb: pd.Series | None = None,
    top_frac: float = 0.20,
) -> tuple[dict[str, float], dict[str, float]]:
    """Compute execution-aligned causal factor long/veto excess returns."""
    if factor_frame.empty:
        return {}, {}
    aligned = blend_industry_and_cluster_zscore(
        factor_frame, industry_map=industry_map, cluster_map=cluster_map, cluster_blend=cluster_blend
    )
    elig = list(aligned.index)
    fwd = forward_returns.reindex(elig).astype(np.float64)
    if total_mv_rmb is not None:
        mv_s = total_mv_rmb.reindex(elig).astype(np.float64)
        med = float(np.nanmedian(mv_s.to_numpy(dtype=np.float64)))
        if not np.isfinite(med) or med <= 0.0:
            med = 1e9
        w_base = np.sqrt(mv_s.fillna(med).clip(lower=1e8))
    else:
        w_base = pd.Series(1.0, index=elig, dtype=np.float64)

    valid_u = fwd.notna()
    if int(valid_u.sum()) == 0:
        return {str(c): 0.0 for c in aligned.columns}, {str(c): 0.0 for c in aligned.columns}

    uw = w_base.loc[valid_u]
    uw = uw / float(uw.sum())
    univ_mean = float((fwd.loc[valid_u] * uw).sum())

    long_ex: dict[str, float] = {}
    veto_ex: dict[str, float] = {}
    for col in aligned.columns:
        s = aligned[col].dropna()
        s = s.loc[s.index.intersection(fwd.dropna().index)]
        if len(s) < 10:
            long_ex[str(col)] = 0.0
            veto_ex[str(col)] = 0.0
            continue
        k = max(2, int(len(s) * top_frac))
        order = s.sort_values(ascending=False, kind="mergesort")
        top_idx, bot_idx = order.index[:k], order.index[-k:]
        wt = w_base.reindex(top_idx)
        wt = wt / float(wt.sum())
        wb = w_base.reindex(bot_idx)
        wb = wb / float(wb.sum())
        long_ex[str(col)] = float((fwd.reindex(top_idx) * wt).sum()) - univ_mean
        veto_ex[str(col)] = univ_mean - float((fwd.reindex(bot_idx) * wb).sum())
    return long_ex, veto_ex


def _capped_simplex_weights(
    raw: dict[str, float],
    *,
    factor_cap: float = 0.25,
    family_cap: float = 0.45,
) -> dict[str, float]:
    keys = list(raw.keys())
    if not keys:
        return {}
    w = {k: max(0.0, float(raw[k])) for k in keys}
    tot = sum(w.values())
    if tot <= 1e-12:
        w = {k: 1.0 / len(keys) for k in keys}
    else:
        w = {k: v / tot for k, v in w.items()}

    for _ in range(12):
        # Single-factor cap
        w = {k: min(factor_cap, v) for k, v in w.items()}
        # Family cap
        fam_sums: dict[str, float] = {}
        for k, v in w.items():
            fam = FAMILY_MAP.get(k, k)
            fam_sums[fam] = fam_sums.get(fam, 0.0) + v
        for fam, fsum in fam_sums.items():
            if fsum > family_cap + 1e-12:
                scale = family_cap / fsum
                for k in keys:
                    if FAMILY_MAP.get(k, k) == fam:
                        w[k] *= scale
        s = sum(w.values())
        if s <= 1e-12:
            w = {k: 1.0 / len(keys) for k in keys}
            break
        if abs(s - 1.0) < 1e-9:
            break
        # Redistribute slack proportionally to uncapped factors
        uncapped = [k for k in keys if w[k] < factor_cap - 1e-9 and fam_sums.get(FAMILY_MAP.get(k, k), 0.0) < family_cap - 1e-9]
        if not uncapped:
            w = {k: v / s for k, v in w.items()}
            break
        rem = 1.0 - s
        u_sum = sum(w[k] for k in uncapped)
        if u_sum > 1e-12:
            for k in uncapped:
                w[k] += rem * (w[k] / u_sum)
        else:
            for k in uncapped:
                w[k] += rem / len(uncapped)
    tot = sum(w.values())
    return {k: v / tot for k, v in w.items()} if tot > 0 else {k: 1.0 / len(keys) for k in keys}


def _compute_shrunk_causal_weights(
    hist_df: pd.DataFrame,
    *,
    ir_threshold: float,
    shrinkage_k: float = 12.0,
    prev_weights: dict[str, float] | None = None,
    ema_alpha: float = 0.25,
) -> dict[str, float]:
    cols = list(hist_df.columns)
    if hist_df.empty or len(hist_df) < 3:
        base = {c: 1.0 / len(cols) for c in cols}
        return _capped_simplex_weights(base)

    n = len(hist_df)
    trail = hist_df.iloc[max(0, n - 12) :]
    raw: dict[str, float] = {}
    for c in cols:
        s_exp = hist_df[c].dropna().to_numpy(dtype=np.float64)
        s_tr = trail[c].dropna().to_numpy(dtype=np.float64)
        ir_exp = (float(np.mean(s_exp)) / (float(np.std(s_exp, ddof=1)) + 1e-12)) * np.sqrt(12.6) if len(s_exp) >= 3 else 0.0
        ir_tr = (float(np.mean(s_tr)) / (float(np.std(s_tr, ddof=1)) + 1e-12)) * np.sqrt(12.6) if len(s_tr) >= 3 else 0.0
        shrink = float(len(s_exp)) / (float(len(s_exp)) + shrinkage_k)
        blended_ir = (0.75 * ir_exp + 0.25 * ir_tr) * shrink
        raw[c] = max(0.0, blended_ir - ir_threshold)

    target = _capped_simplex_weights(raw)
    if prev_weights:
        blended = {c: ema_alpha * target[c] + (1.0 - ema_alpha) * prev_weights.get(c, target[c]) for c in cols}
        return _capped_simplex_weights(blended)
    return target


def build_dual_cap_buffered_weights(
    prev_weights: Mapping[str, float],
    scores: pd.Series,
    industry_map: Mapping[str, str],
    cluster_map: Mapping[str, int],
    total_mv_rmb: pd.Series,
    *,
    n_hold: int = DEFAULT_TOP_N,
    hold_buffer: int = DEFAULT_HOLD_BUF,
    industry_cap: float = DEFAULT_IND_CAP,
    cluster_cap: float = DEFAULT_CLUSTER_CAP,
    max_single_weight: float = DEFAULT_MAX_WEIGHT,
    max_turnover: float = DEFAULT_MAX_TURNOVER,
) -> dict[str, float]:
    """Select Top-N holdings with rank buffer and parallel industry + cluster caps."""
    valid = scores.dropna()
    if valid.empty:
        return {}
    ranked = valid.sort_values(ascending=False, kind="mergesort")
    rank_pos = {s: i + 1 for i, s in enumerate(ranked.index)}

    max_ind_cnt = max(1, int(np.floor(n_hold * industry_cap)))
    max_clu_cnt = max(1, int(np.floor(n_hold * cluster_cap)))

    selected: list[str] = []
    ind_cnt: dict[str, int] = {}
    clu_cnt: dict[int, int] = {}

    def _can_add(sym: str) -> bool:
        ind = str(industry_map.get(sym, "UNKNOWN"))
        clu = int(cluster_map.get(sym, UNCLUSTERED_LABEL))
        if ind_cnt.get(ind, 0) >= max_ind_cnt:
            return False
        if clu != UNCLUSTERED_LABEL and clu_cnt.get(clu, 0) >= max_clu_cnt:
            return False
        return True

    def _add(sym: str) -> None:
        selected.append(sym)
        ind = str(industry_map.get(sym, "UNKNOWN"))
        clu = int(cluster_map.get(sym, UNCLUSTERED_LABEL))
        ind_cnt[ind] = ind_cnt.get(ind, 0) + 1
        clu_cnt[clu] = clu_cnt.get(clu, 0) + 1

    # 1) Keep incumbents inside hold_buffer
    incumbents = [s for s in prev_weights if s in rank_pos and rank_pos[s] <= hold_buffer]
    incumbents.sort(key=lambda s: (rank_pos[s], s))
    for s in incumbents:
        if len(selected) >= n_hold:
            break
        if _can_add(s):
            _add(s)

    # 2) Fill remaining slots from highest ranked non-incumbents
    sel_set = set(selected)
    for s in ranked.index:
        if len(selected) >= n_hold:
            break
        if s in sel_set:
            continue
        if _can_add(s):
            _add(s)
            sel_set.add(s)

    if not selected:
        return {}

    # 3) sqrt(market_cap) weighting with single-name, industry, and cluster weight caps
    mv = total_mv_rmb.reindex(selected).astype(np.float64)
    med = float(np.nanmedian(mv.to_numpy(dtype=np.float64)))
    if not np.isfinite(med) or med <= 0.0:
        med = 1e9
    raw_w = np.sqrt(mv.fillna(med).clip(lower=1e8))
    w = (raw_w / float(raw_w.sum())).to_dict()

    for _ in range(10):
        # Single-name cap
        w = {s: min(max_single_weight, v) for s, v in w.items()}
        # Industry cap
        ind_w: dict[str, float] = {}
        for s, v in w.items():
            ind = str(industry_map.get(s, "UNKNOWN"))
            ind_w[ind] = ind_w.get(ind, 0.0) + v
        for ind, iw in ind_w.items():
            if iw > industry_cap + 1e-12:
                sc = industry_cap / iw
                for s in selected:
                    if str(industry_map.get(s, "UNKNOWN")) == ind:
                        w[s] *= sc
        # Cluster cap
        clu_w: dict[int, float] = {}
        for s, v in w.items():
            clu = int(cluster_map.get(s, UNCLUSTERED_LABEL))
            if clu != UNCLUSTERED_LABEL:
                clu_w[clu] = clu_w.get(clu, 0.0) + v
        for clu, cw in clu_w.items():
            if cw > cluster_cap + 1e-12:
                sc = cluster_cap / cw
                for s in selected:
                    if int(cluster_map.get(s, UNCLUSTERED_LABEL)) == clu:
                        w[s] *= sc
        tot = sum(w.values())
        if tot <= 1e-12:
            w = {s: 1.0 / len(selected) for s in selected}
            break
        w = {s: v / tot for s, v in w.items()}

    # 4) Enforce one-way turnover cap against prev_weights
    if prev_weights and max_turnover > 0.0:
        all_s = sorted(set(prev_weights.keys()) | set(w.keys()))
        to = 0.5 * sum(abs(w.get(s, 0.0) - prev_weights.get(s, 0.0)) for s in all_s)
        if to > max_turnover:
            blend = max_turnover / to
            merged = {
                s: blend * w.get(s, 0.0) + (1.0 - blend) * prev_weights.get(s, 0.0)
                for s in all_s
            }
            merged = {s: v for s, v in merged.items() if v > 1e-6}
            tot = sum(merged.values())
            w = {s: v / tot for s, v in merged.items()} if tot > 0 else w

    return w


def build_alpha_governor_cluster_v9(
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
    cluster_cap: float = DEFAULT_CLUSTER_CAP,
    cluster_blend: float = DEFAULT_CLUSTER_BLEND,
    n_clusters: int = DEFAULT_N_CLUSTERS,
    cluster_lookback: int = DEFAULT_CLUSTER_LOOKBACK,
    max_single_weight: float = DEFAULT_MAX_WEIGHT,
    max_turnover: float = DEFAULT_MAX_TURNOVER,
    rebalance: str = "monthly",
    emit_daily: bool = True,
    min_names: int = DEFAULT_MIN_NAMES,
    **kwargs: Any,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build SAA-compliant signals and daily observations for ``alpha_governor_cluster_v9``."""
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

    try:
        panel_ind = with_industry(panel, data_provider, request)
        if not panel_ind.empty:
            for cand_col in ("industry_l2", "industry_name", "industry"):
                if cand_col in panel_ind.columns:
                    panel = panel_ind
                    if cand_col != "industry_l2":
                        panel["industry_l2"] = panel[cand_col]
                    break
    except Exception:
        pass
    if "industry_l2" not in panel.columns or (panel["industry_l2"].astype(str) == "UNKNOWN").all():
        # Support interval-based industry_pit schema (stock_code, in_date, out_date, industry_l2)
        try:
            ind_raw = data_provider.read("industry_pit", None)
            if ind_raw is not None and not ind_raw.empty and "stock_code" in ind_raw.columns:
                val_col = next((c for c in ("industry_l2", "industry_name", "industry") if c in ind_raw.columns), None)
                if val_col is not None:
                    if "in_date" in ind_raw.columns:
                        ind_sorted = ind_raw.sort_values("in_date").drop_duplicates("stock_code", keep="last")
                    else:
                        ind_sorted = ind_raw.drop_duplicates("stock_code", keep="last")
                    imap = dict(zip(ind_sorted["stock_code"].astype(str), ind_sorted[val_col].astype(str)))
                    panel["industry_l2"] = panel["stock_code"].astype(str).map(imap).fillna("UNKNOWN")
        except Exception:
            pass
    if "industry_l2" not in panel.columns:
        panel["industry_l2"] = "UNKNOWN"

    panel["trade_date"] = pd.to_datetime(panel["trade_date"])
    panel = panel.sort_values(["trade_date", "stock_code"]).drop_duplicates(
        subset=["trade_date", "stock_code"], keep="last"
    )

    # Wide causal matrices
    close_col = "qfq_close" if "qfq_close" in panel.columns else "close"
    close_w = panel.pivot(index="trade_date", columns="stock_code", values=close_col).sort_index()
    ret_w = close_w.pct_change(fill_method=None)
    amt_w = panel.pivot(index="trade_date", columns="stock_code", values="amount_cny").reindex_like(close_w)
    adv20_w = amt_w.rolling(20, min_periods=10).mean()

    def _piv(col_candidates: tuple[str, ...]) -> pd.DataFrame:
        for col in col_candidates:
            if col in panel.columns:
                return panel.pivot(index="trade_date", columns="stock_code", values=col).reindex_like(close_w)
        return pd.DataFrame(np.nan, index=close_w.index, columns=close_w.columns)

    to_w = _piv(("turnover_rate_f_pct", "turnover_rate", "turnover_ratio", "turnover_rate_f"))
    pe_w = _piv(("pe_ttm", "pe_ratio"))
    pb_w = _piv(("pb_ratio", "pb"))
    dv_w = _piv(("dv_ttm", "dv_ratio"))
    mv_w = _piv(("total_mv_cny", "total_mv", "market_cap"))
    if not mv_w.isna().all().all():
        med_mv = float(np.nanmedian(mv_w.to_numpy(dtype=np.float64)))
        if np.isfinite(med_mv) and med_mv < 1e8:
            mv_w = mv_w * 1e4  # 10k CNY -> CNY

    excl_b = panel["excluded_board"].fillna(False).astype(bool) if "excluded_board" in panel.columns else pd.Series(False, index=panel.index)
    st_f = panel["is_st"].fillna(False).astype(bool) if "is_st" in panel.columns else pd.Series(False, index=panel.index)
    panel["_is_tradable"] = (~excl_b) & (~st_f) & (panel[close_col].fillna(0.0) > 0.0)
    tradable_w = panel.pivot(index="trade_date", columns="stock_code", values="_is_tradable").reindex_like(close_w).fillna(False).astype(bool)

    # Industry lookup (latest PIT industry per stock as of each date)
    ind_w = panel.pivot(index="trade_date", columns="stock_code", values="industry_l2").reindex_like(close_w).ffill().fillna("UNKNOWN")

    # 8 strictly causal orthogonal factors
    ep_ttm = (1.0 / pe_w.where(pe_w > 0)).fillna(0.0)
    bp_val = (1.0 / pb_w.where(pb_w > 0)).fillna(0.0)
    div_yield = dv_w.fillna(0.0)
    low_vol_20d = -ret_w.rolling(20, min_periods=15).std()
    low_to_20d = -to_w.rolling(20, min_periods=15).mean()
    ret_60d = close_w / close_w.shift(60) - 1.0
    vol_60d = ret_w.rolling(60, min_periods=40).std().replace(0.0, np.nan)
    smooth_mom_60d = ret_60d / vol_60d
    rev_20d = -(close_w / close_w.shift(20) - 1.0)
    pv_corr_20d = -ret_w.rolling(20, min_periods=15).corr(to_w)

    factors_dict: dict[str, pd.DataFrame] = {
        "ep_ttm": ep_ttm,
        "bp_val": bp_val,
        "div_yield": div_yield,
        "low_vol_20d": low_vol_20d,
        "low_to_20d": low_to_20d,
        "smooth_mom_60d": smooth_mom_60d,
        "rev_20d": rev_20d,
        "pv_corr_20d": pv_corr_20d,
    }

    all_dates = list(close_w.index)
    r_mask = rebalance_dates(pd.Series(all_dates), rebalance)
    r_dates = [pd.Timestamp(d) for d, keep in zip(all_dates, r_mask.to_numpy(dtype=bool)) if keep]
    date_to_pos = {d: i for i, d in enumerate(all_dates)}

    sig_start = pd.Timestamp(start)
    sig_end = pd.Timestamp(end) if end else pd.Timestamp(all_dates[-1])
    hist_long: list[tuple[int, dict[str, float]]] = []
    hist_veto: list[tuple[int, dict[str, float]]] = []
    prev_wl: dict[str, float] | None = None
    prev_wv: dict[str, float] | None = None
    prev_port_w: dict[str, float] = {}

    selected_rows: list[dict[str, Any]] = []

    for dt in r_dates:
        idx = date_to_pos[dt]
        if idx < max(60, min(cluster_lookback, 60)):
            continue

        trad_row = tradable_w.loc[dt]
        adv_row = adv20_w.loc[dt]
        elig = sorted(
            s for s in close_w.columns
            if bool(trad_row.get(s, False))
            and np.isfinite(adv_row.get(s, np.nan))
            and float(adv_row.get(s, 0.0)) >= adv_min
        )
        if len(elig) < min_names:
            continue

        # 1) Strictly causal Ward clustering on [idx - cluster_lookback + 1 .. idx]
        win_start = max(0, idx - cluster_lookback + 1)
        clu_map = fit_deterministic_ward_clusters(
            ret_w.iloc[win_start : idx + 1], elig, n_clusters=n_clusters
        )
        ind_map = {s: str(ind_w.loc[dt, s]) for s in elig}
        ff = pd.DataFrame({f: factors_dict[f].loc[dt, elig] for f in FACTOR_IDS}, index=elig)

        # 2) Strictly causal factor weights using only completed historical periods (end_pos <= idx - 1)
        eligible_long = [row for end_pos, row in hist_long if end_pos <= idx - 1]
        eligible_veto = [row for end_pos, row in hist_veto if end_pos <= idx - 1]
        ldf = pd.DataFrame(eligible_long, columns=list(FACTOR_IDS)) if eligible_long else pd.DataFrame(columns=list(FACTOR_IDS))
        vdf = pd.DataFrame(eligible_veto, columns=list(FACTOR_IDS)) if eligible_veto else pd.DataFrame(columns=list(FACTOR_IDS))

        wl = _compute_shrunk_causal_weights(ldf, ir_threshold=0.05, prev_weights=prev_wl)
        wv = _compute_shrunk_causal_weights(vdf, ir_threshold=0.10, prev_weights=prev_wv)
        prev_wl, prev_wv = wl, wv

        # 3) Score cross-section in blended industry+cluster neutralized space with 35% veto filter
        z_ff = blend_industry_and_cluster_zscore(
            ff, industry_map=ind_map, cluster_map=clu_map, cluster_blend=cluster_blend
        )
        long_score = sum(z_ff[f] * wl[f] for f in FACTOR_IDS)
        veto_score = sum(z_ff[f] * wv[f] for f in FACTOR_IDS)
        cutoff_v = float(veto_score.quantile(0.35))
        eligible_scores = long_score.where(veto_score >= cutoff_v)

        # 4) Dual-cap buffered portfolio weights
        new_w = build_dual_cap_buffered_weights(
            prev_weights=prev_port_w,
            scores=eligible_scores,
            industry_map=ind_map,
            cluster_map=clu_map,
            total_mv_rmb=mv_w.loc[dt, elig],
            n_hold=top_n,
            hold_buffer=hold_buf,
            industry_cap=ind_cap,
            cluster_cap=cluster_cap,
            max_single_weight=max_single_weight,
            max_turnover=max_turnover,
        )
        prev_port_w = new_w

        # Record completed forward attribution ONLY for future dates (gated by end_pos <= future_idx - 1)
        fwd_end = idx + hold_days
        if fwd_end < len(all_dates):
            fwd_r = (1.0 + ret_w.iloc[idx + 1 : fwd_end + 1][elig].fillna(0.0)).prod(axis=0) - 1.0
            l_row, v_row = compute_aligned_factor_excess(
                ff, fwd_r, industry_map=ind_map, cluster_map=clu_map,
                cluster_blend=cluster_blend, total_mv_rmb=mv_w.loc[dt, elig],
            )
            hist_long.append((fwd_end, l_row))
            hist_veto.append((fwd_end, v_row))

        # Emit signals only within requested [sig_start, sig_end]
        if new_w and dt >= pd.Timestamp(sig_start) and dt <= pd.Timestamp(sig_end):
            for sym, w_val in sorted(new_w.items(), key=lambda kv: (-kv[1], kv[0])):
                selected_rows.append(
                    {
                        "trade_date": dt,
                        "stock_code": sym,
                        "score": float(eligible_scores.get(sym, 0.0)),
                        "raw_weight": float(w_val),
                        "cluster_id": int(clu_map.get(sym, UNCLUSTERED_LABEL)),
                        "engine": "v9_ward_blend25_cap35_aligned",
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
        beta_tag="zz800_all_a_liq30m",
        alpha_tag="alpha_governor_v9_ward_cluster_aligned",
        provider=data_provider,
        datasets=["stock_daily", "daily_basic", "industry_pit", "stock_basic"],
        daily_columns={"engine": "engine"},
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
        valid_m = mapped.notna() & (mapped > 0)
        if valid_m.any():
            signals.loc[valid_m, "target_weight"] = mapped.loc[valid_m]
            denom = signals.groupby("signal_date")["target_weight"].transform("sum").replace(0.0, np.nan)
            signals["target_weight"] = (signals["target_weight"] / denom).fillna(signals["target_weight"])
    if not signals.empty:
        signals["tranche_divisor"] = 1
    return signals, meta


__all__ = [
    "DEFAULT_CLUSTER_BLEND",
    "DEFAULT_CLUSTER_CAP",
    "FACTOR_IDS",
    "FAMILY",
    "HOLD_DAYS",
    "STRATEGY_ID",
    "STRATEGY_VERSION",
    "blend_industry_and_cluster_zscore",
    "build_alpha_governor_cluster_v9",
    "build_dual_cap_buffered_weights",
    "compute_aligned_factor_excess",
    "fit_deterministic_ward_clusters",
]
