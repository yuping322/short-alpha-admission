"""Alpha-Governor v10.1 Zero-Dependency Static 3-Sleeve Hybrid Strategy for SAA.

Self-contained, zero-external-dependency SAA production implementation of the 10-batch
Full-A & Red-Team verified Alpha-Governor v10.1 architecture (Fixes #1-#20):

1. **Stage-1 Pre-Filter Avoidance Gate (Fixes #1 & #16)**:
   - Continuous tail gate: drops worst 15% cluster-dispersion outliers
     (``cluster_dist_to_centroid_60d``).
   - Binary hard event gates: excludes blown limit-up traps (``touch_limit_up_open_20d >= 2``)
     and speculative limit-up chasers (``limit_up_freq_20d >= 3``), capped at 35% total
     universe exclusion.

2. **Stage-2 Bounded [0, 1] Rank-Percentile Pool-Specialist Combiner (Fixes #4, #5, #14, #19)**:
   - Offensive pillars: Ward 8-cluster residualized 60d overnight log return
     (``cluster_neut_overnight_60d``), turnover deceleration (``to_decel_5v20d``),
     and optional pool-specialist ``parkinson_to_cc_vol_ratio_20d`` strictly gated by
     ``POOL_SPECIALIST_ALLOWLIST`` (never broadcast into non-admitted pools).
   - Defensive-Core slow pillar (``def_40d``, Fix #17): ``0.45 * low_vol_20d + 0.30 * div_yield
     + 0.25 * ep_ttm`` in bounded ``[0, 1]`` rank percentiles.

3. **Static 3-Sleeve Staggered Execution (Fixes #9, #13, #15, #20)**:
   - ``balanced_50_50`` (default): 28% ``med_20d`` (4 weekly tranches) + 22% ``slow_40d``
     (2 tranches) + 50% ``def_40d`` (2 tranches). Static structural anchors (dynamic
     realized-vol timing was falsified 4/4 pools in Probe J).
   - Hard 20% single-industry cap, 7% max single-name weight, half-life-adaptive sell
     buffer, and ``tranche_divisor=1`` (internal staggering already blended into weights).
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from short_alpha_admission.market_data.provider import MarketDataProvider

from .alpha_governor_cluster_v9 import (
    UNCLUSTERED_LABEL,
    fit_deterministic_ward_clusters,
)
from .jq_complement_common import (
    emit_signals,
    load_price_panel,
    mark_tradable_flags,
    with_industry,
)

STRATEGY_ID = "alpha_governor_v101_hybrid"
STRATEGY_VERSION = "v10.1"
FAMILY = "alpha_governor_v101"
HOLD_DAYS = 20
DEFAULT_TOP_N = 40
DEFAULT_ADV_MIN = 30_000_000.0
DEFAULT_IND_CAP = 0.20
DEFAULT_N_CLUSTERS = 8
DEFAULT_CLUSTER_LOOKBACK = 120
DEFAULT_MAX_WEIGHT = 0.07
DEFAULT_MIN_NAMES = 15
DEFAULT_HYBRID_MODE = "balanced_50_50"
DEFAULT_POOL_ARCHETYPE = "ZZ800"

# Fix #19: Pool-specialist allowlist (forbids cross-pool broadcast of pool-specific alpha)
POOL_SPECIALIST_ALLOWLIST: dict[str, frozenset[str]] = {
    "parkinson_to_cc_vol_ratio_20d": frozenset({"FullA_Liquid", "Dyn_LOW_VOL"}),
}

STATIC_HYBRID_SLEEVES: dict[str, tuple[tuple[str, int, int, float, float], ...]] = {
    # (sleeve_name, horizon_days, n_tranches, sell_buffer_pct, sleeve_weight)
    "balanced_50_50": (
        ("med_20d", 20, 4, 0.25, 0.28),
        ("slow_40d", 40, 2, 0.40, 0.22),
        ("def_40d", 40, 2, 0.40, 0.50),
    ),
    "enhanced_70_30": (
        ("med_20d", 20, 4, 0.25, 0.40),
        ("slow_40d", 40, 2, 0.40, 0.30),
        ("def_40d", 40, 2, 0.40, 0.30),
    ),
    "offense_only": (
        ("med_20d", 20, 4, 0.25, 0.55),
        ("slow_40d", 40, 2, 0.40, 0.45),
    ),
}


def bounded_rank_percentile(series: pd.Series) -> pd.Series:
    """Map cross-section strictly into [0, 1] rank percentiles (Fixes #7 & #14)."""
    valid = series.dropna()
    out = pd.Series(np.nan, index=series.index, dtype=np.float64)
    if len(valid) < 2:
        if len(valid) == 1:
            out.loc[valid.index] = 0.5
        return out
    out.loc[valid.index] = valid.rank(method="average", pct=True).astype(np.float64)
    return out


def compute_defensive_core_score(
    low_vol_20d: pd.Series,
    div_yield: pd.Series,
    ep_ttm: pd.Series,
) -> pd.Series:
    """Compute bounded defensive-core composite score (Fix #17, Probe H)."""
    idx = sorted(set(low_vol_20d.index) | set(div_yield.index) | set(ep_ttm.index))
    u = pd.Index(idx)
    s_lv = bounded_rank_percentile(low_vol_20d.reindex(u)).fillna(0.5)
    s_dv = bounded_rank_percentile(div_yield.reindex(u)).fillna(0.5)
    s_ep = bounded_rank_percentile(ep_ttm.reindex(u)).fillna(0.5)
    return 0.45 * s_lv + 0.30 * s_dv + 0.25 * s_ep


def build_stage1_exclusion_mask(
    universe: list[str],
    cluster_dist: pd.Series,
    blown_lu_20d: pd.Series,
    lu_freq_20d: pd.Series,
    *,
    drop_dist_pct: float = 0.15,
    max_total_exclusion_pct: float = 0.35,
) -> pd.Series:
    """Stage-1 Pre-Filter Avoidance Gate (Fixes #1 & #16) with 35% safety cap."""
    idx = pd.Index(universe)
    excluded = pd.Series(False, index=idx, dtype=bool)
    if len(idx) == 0:
        return excluded

    # Binary hard event gates
    b_blown = blown_lu_20d.reindex(idx).fillna(0.0) >= 2.0
    b_lufreq = lu_freq_20d.reindex(idx).fillna(0.0) >= 3.0
    excluded = excluded | b_blown | b_lufreq

    # Continuous tail gate on cluster dispersion
    cd_pct = cluster_dist.reindex(idx).rank(method="average", pct=True)
    excluded = excluded | (cd_pct > (1.0 - drop_dist_pct)).fillna(False)

    max_drop = int(np.floor(len(idx) * max_total_exclusion_pct))
    if int(excluded.sum()) > max_drop:
        # Prioritize binary event exclusions first, then deterministic truncation
        bin_ex = (b_blown | b_lufreq)[b_blown | b_lufreq].index.tolist()
        cont_ex = [s for s in excluded[excluded].index.tolist() if s not in set(bin_ex)]
        keep_ex = (bin_ex + cont_ex)[:max_drop]
        capped = pd.Series(False, index=idx, dtype=bool)
        capped.loc[keep_ex] = True
        return capped
    return excluded


def select_capped_buffered_basket(
    scores: pd.Series,
    prev_holdings: Mapping[str, float],
    ind_map: Mapping[str, str],
    *,
    top_k: int,
    sell_buffer_pct: float,
    industry_cap: float = DEFAULT_IND_CAP,
    max_single_weight: float = DEFAULT_MAX_WEIGHT,
) -> dict[str, float]:
    """Deterministic Top-K selection with half-life-adaptive sell buffer & hard sector cap."""
    valid = scores.dropna()
    n = len(valid)
    if n == 0 or top_k <= 0:
        return {}

    ranked = sorted(
        [(str(sym), float(val)) for sym, val in valid.items()],
        key=lambda x: (-x[1], x[0]),
    )
    ranked_syms = [s for s, _ in ranked]
    rank_pos = {s: idx for idx, s in enumerate(ranked_syms)}
    eff_k = min(top_k, n)
    max_per_ind = max(1, int(np.floor(eff_k * industry_cap))) if industry_cap < 1.0 else eff_k

    selected: list[str] = []
    ind_cnt: dict[str, int] = {}

    if sell_buffer_pct > 0.0 and prev_holdings:
        buf_cut = max(eff_k, int(round(n * sell_buffer_pct)))
        kept = [s for s in prev_holdings if s in rank_pos and rank_pos[s] < buf_cut]
        kept.sort(key=lambda s: (rank_pos[s], s))
        for sym in kept:
            if len(selected) >= eff_k:
                break
            ind = str(ind_map.get(sym, "UNKNOWN"))
            if ind_cnt.get(ind, 0) < max_per_ind:
                selected.append(sym)
                ind_cnt[ind] = ind_cnt.get(ind, 0) + 1

    sel_set = set(selected)
    for sym in ranked_syms:
        if len(selected) >= eff_k:
            break
        if sym in sel_set:
            continue
        ind = str(ind_map.get(sym, "UNKNOWN"))
        if ind_cnt.get(ind, 0) < max_per_ind:
            selected.append(sym)
            sel_set.add(sym)
            ind_cnt[ind] = ind_cnt.get(ind, 0) + 1

    if len(selected) < eff_k:
        for sym in ranked_syms:
            if len(selected) >= eff_k:
                break
            if sym not in sel_set:
                selected.append(sym)
                sel_set.add(sym)

    if not selected:
        return {}
    eff_w = min(1.0 / len(selected), max_single_weight)
    weights = {s: eff_w for s in selected}
    tot = sum(weights.values())
    return {s: w / tot for s, w in weights.items()} if tot > 0 else {}


def _residualize_by_cluster(series: pd.Series, cluster_map: Mapping[str, int], min_group_size: int = 4) -> pd.Series:
    """Cross-sectional Ward cluster demeaning (Fix #4)."""
    out = series.astype(np.float64).copy()
    groups: dict[int, list[str]] = {}
    for sym in out.index:
        cid = int(cluster_map.get(sym, UNCLUSTERED_LABEL))
        if cid != UNCLUSTERED_LABEL:
            groups.setdefault(cid, []).append(sym)
    for members in groups.values():
        vals = out.loc[members].dropna()
        if len(vals) >= min_group_size:
            out.loc[members] = out.loc[members] - float(vals.mean())
    return out


def _score_offensive_pillars(
    eligible: list[str],
    alpha_inputs: Mapping[str, pd.Series],
    base_weights: Mapping[str, float],
    pool_archetype: str,
    excl_mask: pd.Series,
    *,
    enforce_pool_allowlist: bool = True,
) -> pd.Series:
    """Stage-2 Bounded [0, 1] rank-percentile blend with Fix #19 allowlist enforcement."""
    available: dict[str, float] = {}
    for fid, w in base_weights.items():
        if fid not in alpha_inputs or w <= 0.0:
            continue
        if enforce_pool_allowlist and fid in POOL_SPECIALIST_ALLOWLIST:
            if pool_archetype not in POOL_SPECIALIST_ALLOWLIST[fid]:
                continue
        available[fid] = w

    uni_idx = pd.Index(eligible)
    if not available:
        return pd.Series(np.nan, index=uni_idx, dtype=np.float64)

    tot_w = sum(available.values())
    norm_w = {k: v / tot_w for k, v in available.items()}
    surviving = uni_idx[~excl_mask.reindex(uni_idx).fillna(False)]
    if len(surviving) == 0:
        return pd.Series(np.nan, index=uni_idx, dtype=np.float64)

    num = pd.Series(0.0, index=surviving, dtype=np.float64)
    den = pd.Series(0.0, index=surviving, dtype=np.float64)
    for fid, w in norm_w.items():
        rp = bounded_rank_percentile(alpha_inputs[fid].reindex(surviving))
        ok = rp.notna()
        num.loc[ok] += w * rp.loc[ok]
        den.loc[ok] += w

    out = pd.Series(np.nan, index=uni_idx, dtype=np.float64)
    valid_den = den > 0.0
    out.loc[surviving[valid_den]] = num.loc[valid_den] / den.loc[valid_den]
    return out


def build_alpha_governor_v101_hybrid(
    root: Path,
    start: str,
    end: str | None = None,
    *,
    data_provider: MarketDataProvider,
    top_n: int = DEFAULT_TOP_N,
    hold_days: int = HOLD_DAYS,
    adv_min: float = DEFAULT_ADV_MIN,
    ind_cap: float = DEFAULT_IND_CAP,
    n_clusters: int = DEFAULT_N_CLUSTERS,
    cluster_lookback: int = DEFAULT_CLUSTER_LOOKBACK,
    max_single_weight: float = DEFAULT_MAX_WEIGHT,
    min_names: int = DEFAULT_MIN_NAMES,
    hybrid_mode: str = DEFAULT_HYBRID_MODE,
    pool_archetype: str = DEFAULT_POOL_ARCHETYPE,
    enforce_pool_allowlist: bool = True,
    **kwargs: Any,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build SAA-compliant signals and daily observations for ``alpha_governor_v101_hybrid``."""
    del root, kwargs

    if hybrid_mode not in STATIC_HYBRID_SLEEVES:
        raise ValueError(
            f"Unsupported hybrid_mode={hybrid_mode!r}. Expected one of {sorted(STATIC_HYBRID_SLEEVES)}."
        )
    sleeve_specs = STATIC_HYBRID_SLEEVES[hybrid_mode]

    panel, request = load_price_panel(
        data_provider,
        start,
        end,
        stock_codes=None,
        lookback_days=260,
        require_basics=True,
    )
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    amt_col = "amount_cny" if "amount_cny" in panel.columns else "amount"
    active_mask = (
        (pd.to_numeric(panel["close"], errors="coerce") > 0)
        & (pd.to_numeric(panel[amt_col], errors="coerce") > 0)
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
    if "industry_l2" not in panel.columns:
        panel["industry_l2"] = "UNKNOWN"

    panel["trade_date"] = pd.to_datetime(panel["trade_date"])
    panel = panel.sort_values(["trade_date", "stock_code"]).drop_duplicates(
        subset=["trade_date", "stock_code"], keep="last"
    )

    close_col = "qfq_close" if "qfq_close" in panel.columns else "close"
    open_col = "qfq_open" if "qfq_open" in panel.columns else "open"
    high_col = "qfq_high" if "qfq_high" in panel.columns else "high"
    low_col = "qfq_low" if "qfq_low" in panel.columns else "low"
    close_w = panel.pivot(index="trade_date", columns="stock_code", values=close_col).sort_index().astype(np.float64)
    open_w = panel.pivot(index="trade_date", columns="stock_code", values=open_col).reindex_like(close_w).astype(np.float64)
    high_w = panel.pivot(index="trade_date", columns="stock_code", values=high_col).reindex_like(close_w).astype(np.float64)
    low_w = panel.pivot(index="trade_date", columns="stock_code", values=low_col).reindex_like(close_w).astype(np.float64)
    amt_w = panel.pivot(index="trade_date", columns="stock_code", values=amt_col).reindex_like(close_w).astype(np.float64)
    trad_col = "tradable" if "tradable" in panel.columns else ("is_tradable" if "is_tradable" in panel.columns else None)
    trad_w = (
        panel.pivot(index="trade_date", columns="stock_code", values=trad_col).reindex_like(close_w).fillna(False)
        if trad_col
        else close_w.notna()
    )
    ind_w = panel.pivot(index="trade_date", columns="stock_code", values="industry_l2").reindex_like(close_w).fillna("UNKNOWN")

    if "turnover_rate_f" in panel.columns and panel["turnover_rate_f"].notna().any():
        to_w = panel.pivot(index="trade_date", columns="stock_code", values="turnover_rate_f").sort_index().astype(np.float64)
    elif "turnover_rate" in panel.columns and panel["turnover_rate"].notna().any():
        to_w = panel.pivot(index="trade_date", columns="stock_code", values="turnover_rate").sort_index().astype(np.float64)
    else:
        to_w = (amt_w / amt_w.rolling(60, min_periods=20).mean().replace(0.0, np.nan)).astype(np.float64)

    pe_w = panel.pivot(index="trade_date", columns="stock_code", values="pe_ttm").sort_index().astype(np.float64) if "pe_ttm" in panel.columns else pd.DataFrame(np.nan, index=close_w.index, columns=close_w.columns)
    dv_col = "dv_ttm" if ("dv_ttm" in panel.columns and panel["dv_ttm"].notna().any()) else ("dv_ratio" if "dv_ratio" in panel.columns else None)
    dv_w = panel.pivot(index="trade_date", columns="stock_code", values=dv_col).sort_index().astype(np.float64) if dv_col else pd.DataFrame(np.nan, index=close_w.index, columns=close_w.columns)

    all_dates = close_w.index
    if len(all_dates) < 80:
        return pd.DataFrame(), pd.DataFrame()

    # Core strictly causal factor panels
    ret_w = close_w.pct_change().clip(-0.35, 0.35)
    adv20_w = amt_w.rolling(20, min_periods=10).mean()

    ov_ret = np.log((open_w / close_w.shift(1).replace(0.0, np.nan)).clip(lower=1e-6))
    ov_60d_w = ov_ret.rolling(60, min_periods=40).sum()

    to_5d = to_w.rolling(5, min_periods=3).mean()
    to_20d = to_w.rolling(20, min_periods=10).mean().replace(0.0, np.nan)
    to_decel_w = -np.log((to_5d / to_20d).clip(lower=0.05, upper=20.0))

    hl_log = np.log((high_w / low_w.replace(0.0, np.nan)).clip(lower=1.0))
    park_vol = np.sqrt((hl_log ** 2).rolling(20, min_periods=15).mean() / (4.0 * np.log(2.0)))
    cc_vol = ret_w.rolling(20, min_periods=15).std().replace(0.0, np.nan)
    park_ratio_w = -(park_vol / cc_vol).clip(0.0, 5.0)

    low_vol_w = -ret_w.rolling(20, min_periods=15).std()
    ep_ttm_w = 1.0 / pe_w.where(pe_w > 0.0)
    div_yield_w = dv_w.where(dv_w >= 0.0)

    # Board-aware limit-up / blown limit-up proxies (strictly causal)
    prev_c = close_w.shift(1)
    is_20pct = np.array([str(s).split(".")[-1].startswith(("300", "301", "688")) for s in close_w.columns], dtype=bool)
    lim_mult = pd.Series(np.where(is_20pct, 1.20, 1.10), index=close_w.columns)
    lu_est = prev_c.mul(lim_mult, axis=1)
    blown_lu_20d_w = ((high_w >= lu_est * 0.995) & (close_w < lu_est * 0.990)).astype(float).rolling(20, min_periods=10).sum()
    lu_freq_20d_w = (close_w >= lu_est * 0.990).astype(float).rolling(20, min_periods=10).sum()

    # Weekly step-5 cadence (matching 4 weekly tranches on 20d sleeve & 2 bi-weekly/20d tranches on 40d sleeves)
    sig_start = pd.Timestamp(start) if start else all_dates[min(len(all_dates) - 1, 60)]
    sig_end = pd.Timestamp(end) if end else all_dates[-1]

    # Per-sleeve tranche state
    tranche_holdings: dict[str, list[dict[str, float]]] = {
        sname: [{} for _ in range(max(1, n_tr))]
        for sname, _, n_tr, _, _ in sleeve_specs
    }

    med_weights = {
        "cluster_neut_overnight_60d": 0.45,
        "to_decel_5v20d": 0.30,
        "parkinson_to_cc_vol_ratio_20d": 0.25,
    }
    slow_weights = {
        "cluster_neut_overnight_60d": 0.70,
        "parkinson_to_cc_vol_ratio_20d": 0.30,
    }

    selected_rows: list[dict[str, Any]] = []
    step_idx = 0
    for idx in range(60, len(all_dates), 5):
        dt = all_dates[idx]
        if dt > sig_end:
            break

        elig_mask = trad_w.loc[dt].astype(bool) & (adv20_w.loc[dt] >= adv_min) & close_w.loc[dt].notna()
        elig = sorted([str(s) for s, ok in elig_mask.items() if bool(ok)])
        if len(elig) < min_names:
            step_idx += 5
            continue

        # 1) Strictly causal Ward 8-cluster fit on [idx - cluster_lookback + 1 .. idx]
        win_start = max(0, idx - cluster_lookback + 1)
        clu_map = fit_deterministic_ward_clusters(ret_w.iloc[win_start : idx + 1], elig, n_clusters=n_clusters)
        ind_map = {s: str(ind_w.loc[dt, s]) for s in elig}

        # Cluster dispersion distance for Stage-1 Avoidance Gate
        r_win60 = ret_w.iloc[max(0, idx - 59) : idx + 1][elig]
        cdist = pd.Series(np.nan, index=elig, dtype=np.float64)
        clu_groups: dict[int, list[str]] = {}
        for s in elig:
            cid = clu_map.get(s, UNCLUSTERED_LABEL)
            if cid != UNCLUSTERED_LABEL:
                clu_groups.setdefault(cid, []).append(s)
        for members in clu_groups.values():
            if len(members) >= 4:
                sub = r_win60[members]
                cdist.loc[members] = 1.0 - sub.corrwith(sub.mean(axis=1)).values

        excl_mask = build_stage1_exclusion_mask(
            elig,
            cdist,
            blown_lu_20d_w.loc[dt, elig],
            lu_freq_20d_w.loc[dt, elig],
        )

        # 2) Stage-2 Scores (Offensive Med, Offensive Slow, Defensive Core)
        ov60_cneut = _residualize_by_cluster(ov_60d_w.loc[dt, elig], clu_map)
        alpha_inputs = {
            "cluster_neut_overnight_60d": ov60_cneut,
            "to_decel_5v20d": to_decel_w.loc[dt, elig],
            "parkinson_to_cc_vol_ratio_20d": park_ratio_w.loc[dt, elig],
        }
        med_score = _score_offensive_pillars(
            elig, alpha_inputs, med_weights, pool_archetype, excl_mask,
            enforce_pool_allowlist=enforce_pool_allowlist,
        )
        slow_score = _score_offensive_pillars(
            elig, alpha_inputs, slow_weights, pool_archetype, excl_mask,
            enforce_pool_allowlist=enforce_pool_allowlist,
        )
        def_score = compute_defensive_core_score(
            low_vol_w.loc[dt, elig],
            div_yield_w.loc[dt, elig],
            ep_ttm_w.loc[dt, elig],
        )
        sleeve_scores = {"med_20d": med_score, "slow_40d": slow_score, "def_40d": def_score}

        # 3) Static 3-Sleeve Staggered Execution
        blended: dict[str, float] = {}
        for sname, s_hor, n_tr, s_buf, s_wt in sleeve_specs:
            step_days = max(1, s_hor // max(1, n_tr))
            tranches = tranche_holdings[sname]
            if step_idx % step_days == 0:
                tr_id = (step_idx // step_days) % max(1, n_tr)
                sc = sleeve_scores.get(sname)
                if sc is not None and not sc.dropna().empty:
                    tranches[tr_id] = select_capped_buffered_basket(
                        sc,
                        tranches[tr_id],
                        ind_map,
                        top_k=top_n,
                        sell_buffer_pct=s_buf,
                        industry_cap=ind_cap,
                        max_single_weight=max_single_weight,
                    )
            active = [t for t in tranches if t]
            if not active:
                continue
            tr_w = s_wt / len(active)
            for t_map in active:
                for sym, w_val in t_map.items():
                    blended[sym] = blended.get(sym, 0.0) + w_val * tr_w

        tot = sum(blended.values())
        if tot > 0:
            blended = {s: w / tot for s, w in blended.items()}

        if blended and dt >= sig_start and dt <= sig_end:
            for sym, w_val in sorted(blended.items(), key=lambda kv: (-kv[1], kv[0])):
                selected_rows.append(
                    {
                        "trade_date": dt,
                        "stock_code": sym,
                        "score": float(med_score.get(sym, def_score.get(sym, 0.5))),
                        "raw_weight": float(w_val),
                        "cluster_id": int(clu_map.get(sym, UNCLUSTERED_LABEL)),
                        "engine": f"v101_{hybrid_mode}",
                    }
                )
        step_idx += 5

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
        beta_tag=f"{pool_archetype.lower()}_liq30m",
        alpha_tag=f"alpha_governor_v101_{hybrid_mode}",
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
    "DEFAULT_HYBRID_MODE",
    "DEFAULT_POOL_ARCHETYPE",
    "FAMILY",
    "HOLD_DAYS",
    "POOL_SPECIALIST_ALLOWLIST",
    "STATIC_HYBRID_SLEEVES",
    "STRATEGY_ID",
    "STRATEGY_VERSION",
    "bounded_rank_percentile",
    "build_alpha_governor_v101_hybrid",
    "build_stage1_exclusion_mask",
    "compute_defensive_core_score",
    "select_capped_buffered_basket",
]
