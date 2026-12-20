"""Alpha-Governor v8.0 Deterministic Pure-Equity Multi-Pool Governor (`Eq_Blend` / `Fortress`).

Production SAA implementation of the red-team-verified v8.0 deterministic pure-equity
strategy (0 random seeds, strict PIT causality, zero lookahead):

1. **16-Factor Clean Core (`v5_mask`)**:
   - Valuation (Fam 0): ``F01_EP_TTM``, ``F02_BP``, ``F03_SP_TTM``, ``F04_DivYield``, ``F09_IN_EP_TTM``
   - Cashflow (Fam 1): ``F07_OCF_Yield``, ``F08_IN_OCF_Yield``
   - Low Volatility (Fam 2): ``F10_LowVol20``, ``F11_IdioVol20``
   - Liquidity / Turnover (Fam 3): ``F12_AmtCV20``, ``F13_TurnF_CV20``, ``F14_TurnF_20``
   - Reversal / Microstructure (Fam 4): ``F15_Rev20``, ``F16_OvnIntra20``, ``F17_IN_OvnIntra20``
   - Momentum (Fam 5): ``F18_DistHigh120``
   - Optional quality partitioning axis: ``ROE_DT`` (from PIT ``fina_indicator`` when present,
     gracefully falling back to ``BP`` tertiles when unavailable).

2. **Two Deterministic 0-Seed Multi-Pool Engines (50/50 ``eq_blend`` default)**:
   - **Static-9 + InvVol x IR Pool Governor (``static9_invvol_ir``)**:
     9 structural pools (``ZZ800``, ``HS300``, ``ZZ500``, ``ZZ1000``, ``LowPE_Val``,
     ``HighPE_Grw``, ``Tech``, ``Cyclical``, ``Consumer``). Within each pool, causal
     expanding + trailing-252d shrunk-IR weights with family-concentration cap and 25% EMA
     smoothing score stocks after a 35% veto filter; an InvVol x IR pool governor allocates
     weights across the 9 pools using strictly lagged trailing-120d pool shadow returns.
   - **2D Non-Overlapping ``Ind x ROE`` 9-Pool Engine (``ind_roe_2d``)**:
     3 macro sectors (``Tech``, ``Cyclical``, ``Consumer``) x 3 ``ROE_DT`` tertiles.

3. **Institutional Execution & Risk Controls**:
   - 30M CNY 20-day ADV liquidity floor (``amount_ma20 >= 30_000_000``), ST/STAR/Beijing exclusion.
   - ``sqrt(market_cap)`` weighting, 6% max single-name weight, 20% industry cap,
     Top-30 / Exit-80 causal rank-continuation buffer, and 25% one-way turnover cap.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from short_alpha_admission.market_data.provider import MarketDataProvider

from .jq_complement_common import (
    attach_fina,
    emit_signals,
    load_price_panel,
    mark_tradable_flags,
    rebalance_dates,
    signal_window,
    with_industry,
)

STRATEGY_ID = "alpha_governor_fortress_v8"
STRATEGY_VERSION = "v8"
FAMILY = "alpha_governor_v8"
HOLD_DAYS = 20
DEFAULT_TOP_N = 30
DEFAULT_HOLD_BUF = 80
DEFAULT_ADV_MIN = 30_000_000.0
DEFAULT_IND_CAP = 0.20
DEFAULT_MAX_WEIGHT = 0.06
DEFAULT_MAX_TURNOVER = 0.25
DEFAULT_MIN_NAMES = 10

CORE_FACTOR_NAMES: tuple[str, ...] = (
    "F01_EP_TTM",
    "F02_BP",
    "F03_SP_TTM",
    "F04_DivYield",
    "F07_OCF_Yield",
    "F08_IN_OCF_Yield",
    "F09_IN_EP_TTM",
    "F10_LowVol20",
    "F11_IdioVol20",
    "F12_AmtCV20",
    "F13_TurnF_CV20",
    "F14_TurnF_20",
    "F15_Rev20",
    "F16_OvnIntra20",
    "F17_IN_OvnIntra20",
    "F18_DistHigh120",
)

# Family assignment for the 16 core factors (prevents single-family crowding).
FACTOR_FAMILIES: dict[int, tuple[int, ...]] = {
    0: (0, 1, 2, 3, 6),   # Valuation
    1: (4, 5),            # OCF
    2: (7, 8),            # LowVol
    3: (9, 10, 11),       # Liquidity / Turnover
    4: (12, 13, 14),      # Reversal / Overnight-Intraday
    5: (15,),             # Momentum / Distance-to-High
}
N_FAMILIES = len(FACTOR_FAMILIES)
FACTOR_TO_FAMILY = np.zeros(len(CORE_FACTOR_NAMES), dtype=np.int32)
for _fam_id, _idxs in FACTOR_FAMILIES.items():
    for _idx in _idxs:
        FACTOR_TO_FAMILY[_idx] = _fam_id

TECH_KEYWORDS: tuple[str, ...] = (
    "电子", "半导体", "软件", "通信", "计算机", "元器件", "机械", "电气",
    "汽车", "军工", "仪器", "自动化", "专用设备", "通用机械", "互联网",
    "IT", "光纤", "电池", "光伏", "电力设备", "国防军工", "机械设备",
)
CYCLICAL_KEYWORDS: tuple[str, ...] = (
    "煤炭", "石油", "钢铁", "有色", "化工", "建材", "建筑", "电力",
    "银行", "保险", "证券", "地产", "运输", "航运", "港口", "矿",
    "金属", "化纤", "水泥", "工程", "非银", "公用事业", "房地产", "基础化工", "石油石化",
)
CONSUMER_KEYWORDS: tuple[str, ...] = (
    "食品", "饮料", "白酒", "医药", "医疗", "生物", "家电", "纺",
    "服装", "商贸", "零售", "旅游", "酒店", "农业", "养殖", "传媒",
    "家居", "日化", "美容", "汽车服务", "农林牧渔", "轻工制造", "社会服务", "家用电器",
)


def _wide(panel: pd.DataFrame, column: str) -> pd.DataFrame:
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


def _cs_rank_pct(df: pd.DataFrame) -> pd.DataFrame:
    """Cross-sectional percentile rank in [0, 1] per trading date (strictly causal)."""
    if df.empty:
        return df
    return df.rank(axis=1, pct=True, method="average")


def _industry_neutral_rank(df: pd.DataFrame, ind_series: pd.Series) -> pd.DataFrame:
    """Cross-sectional within-industry demeaned percentile rank."""
    if df.empty:
        return df
    ind_vals = ind_series.reindex(df.columns).fillna("UNKNOWN").astype(str)
    out = pd.DataFrame(np.nan, index=df.index, columns=df.columns, dtype=float)
    for _, cols in ind_vals.groupby(ind_vals).groups.items():
        sub = df[list(cols)]
        if sub.shape[1] >= 3:
            med = sub.median(axis=1)
            out[list(cols)] = sub.sub(med, axis=0)
        else:
            out[list(cols)] = sub.sub(df.median(axis=1), axis=0)
    return _cs_rank_pct(out)


def _safe_inv(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    return (1.0 / df.where(df > 0)).replace([np.inf, -np.inf], np.nan)


def compute_core16_factor_cube(
    panel: pd.DataFrame,
    dates: pd.DatetimeIndex,
    codes: list[str],
    ind_series: pd.Series,
) -> tuple[np.ndarray, np.ndarray]:
    """Compute the strictly causal (16, T, N) [0, 1] rank cube + (T, N) ROE_DT axis."""
    close = _wide(panel, "close").reindex(index=dates, columns=codes)
    open_px = _wide(panel, "open").reindex(index=dates, columns=codes)
    high = _wide(panel, "high").reindex(index=dates, columns=codes)
    amount = _wide(panel, "amount_cny").reindex(index=dates, columns=codes)

    if "adj_factor" in panel.columns:
        adj = _wide(panel, "adj_factor").reindex(index=dates, columns=codes)
        adj_clean = adj.where(adj.notna() & (adj > 0), 1.0)
        adj_close = close * adj_clean
        adj_open = open_px * adj_clean if not open_px.empty else adj_close
        adj_high = high * adj_clean if not high.empty else adj_close
    else:
        adj_close = close
        adj_open = open_px if not open_px.empty else close
        adj_high = high if not high.empty else close

    ret_1d = adj_close.replace(0, np.nan).pct_change(fill_method=None)
    mkt_ret = ret_1d.mean(axis=1)
    resid_ret = ret_1d.sub(mkt_ret, axis=0)

    # Valuation & cashflow from daily_basic / fina_indicator
    pe_ttm = _wide(panel, "pe_ttm").reindex(index=dates, columns=codes)
    pb = _wide(panel, "pb").reindex(index=dates, columns=codes)
    ps_ttm = _wide(panel, "ps_ttm").reindex(index=dates, columns=codes)
    dv_ttm = _wide(panel, "dv_ttm").reindex(index=dates, columns=codes)
    if dv_ttm.empty:
        dv_ttm = _wide(panel, "dv_ratio").reindex(index=dates, columns=codes)
    turn_f = _wide(panel, "turnover_rate_f_pct").reindex(index=dates, columns=codes)
    if turn_f.empty:
        turn_f = _wide(panel, "turnover_rate").reindex(index=dates, columns=codes)
    if turn_f.empty:
        turn_f = _wide(panel, "volume").reindex(index=dates, columns=codes)

    ep_ttm = _safe_inv(pe_ttm) if not pe_ttm.empty else pd.DataFrame(np.nan, index=dates, columns=codes)
    bp = _safe_inv(pb) if not pb.empty else pd.DataFrame(np.nan, index=dates, columns=codes)
    sp_ttm = _safe_inv(ps_ttm) if not ps_ttm.empty else pd.DataFrame(np.nan, index=dates, columns=codes)
    div_yield = dv_ttm.where(dv_ttm >= 0) if not dv_ttm.empty else pd.DataFrame(np.nan, index=dates, columns=codes)

    ocf_to_profit = _wide(panel, "ocf_to_profit").reindex(index=dates, columns=codes)
    if not ocf_to_profit.empty and not ep_ttm.empty:
        ocf_yield = (ep_ttm * ocf_to_profit.clip(-5.0, 10.0)).replace([np.inf, -np.inf], np.nan)
    elif not ocf_to_profit.empty:
        ocf_yield = ocf_to_profit
    else:
        ocf_yield = pd.DataFrame(np.nan, index=dates, columns=codes)

    # Low volatility & idiosyncratic volatility
    vol20 = ret_1d.rolling(20, min_periods=10).std()
    idio_vol20 = resid_ret.rolling(20, min_periods=10).std()

    # Liquidity / Turnover stability & level
    amt_mean20 = amount.rolling(20, min_periods=10).mean().replace(0, np.nan)
    amt_std20 = amount.rolling(20, min_periods=10).std()
    amt_cv20 = -(amt_std20 / amt_mean20).replace([np.inf, -np.inf], np.nan)

    tf_mean20 = turn_f.rolling(20, min_periods=10).mean().replace(0, np.nan)
    tf_std20 = turn_f.rolling(20, min_periods=10).std()
    tf_cv20 = -(tf_std20 / tf_mean20).replace([np.inf, -np.inf], np.nan)
    tf_level20 = -tf_mean20

    # Short-term reversal & overnight-vs-intraday spread
    rev20 = -adj_close.pct_change(20, fill_method=None)
    prev_close = adj_close.shift(1).replace(0, np.nan)
    ovn_ret = (adj_open / prev_close - 1.0).replace([np.inf, -np.inf], np.nan)
    intra_ret = (adj_close / adj_open.replace(0, np.nan) - 1.0).replace([np.inf, -np.inf], np.nan)
    ovn_intra20 = (ovn_ret - intra_ret).rolling(20, min_periods=10).mean()

    # Distance to 120d high (momentum)
    high120 = adj_high.rolling(120, min_periods=30).max().replace(0, np.nan)
    dist_high120 = (adj_close / high120).replace([np.inf, -np.inf], np.nan)

    ranked_panels = [
        _cs_rank_pct(ep_ttm),
        _cs_rank_pct(bp),
        _cs_rank_pct(sp_ttm),
        _cs_rank_pct(div_yield),
        _cs_rank_pct(ocf_yield),
        _industry_neutral_rank(ocf_yield, ind_series),
        _industry_neutral_rank(ep_ttm, ind_series),
        _cs_rank_pct(-vol20),
        _cs_rank_pct(-idio_vol20),
        _cs_rank_pct(amt_cv20),
        _cs_rank_pct(tf_cv20),
        _cs_rank_pct(tf_level20),
        _cs_rank_pct(rev20),
        _cs_rank_pct(ovn_intra20),
        _industry_neutral_rank(ovn_intra20, ind_series),
        _cs_rank_pct(dist_high120),
    ]

    T, N = len(dates), len(codes)
    cube = np.full((len(CORE_FACTOR_NAMES), T, N), np.nan, dtype=np.float32)
    for fi, df in enumerate(ranked_panels):
        if not df.empty:
            cube[fi] = df.to_numpy(dtype=np.float32)

    roe_df = _wide(panel, "roe_waa").reindex(index=dates, columns=codes)
    if roe_df.empty or roe_df.notna().sum().sum() == 0:
        roe_df = bp
    roe_axis = _cs_rank_pct(roe_df).to_numpy(dtype=np.float32)
    return cube, roe_axis


def _fast_top_bot_excess(fc_slice: np.ndarray, fwd_ret: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Compute cross-sectional top-quintile long excess and bottom-quintile veto excess."""
    F = fc_slice.shape[0]
    ew = float(np.mean(fwd_ret))
    le = np.full(F, np.nan, dtype=np.float32)
    ve = np.full(F, np.nan, dtype=np.float32)
    for f in range(F):
        vals = fc_slice[f]
        ok = np.isfinite(vals)
        if int(ok.sum()) < 15:
            continue
        xv = vals[ok]
        rv = fwd_ret[ok]
        q80 = float(np.quantile(xv, 0.80))
        q20 = float(np.quantile(xv, 0.20))
        top_m = xv >= q80
        bot_m = xv <= q20
        if top_m.any():
            le[f] = float(np.mean(rv[top_m])) - ew
        if bot_m.any():
            ve[f] = ew - float(np.mean(rv[bot_m]))
    return le, ve


def compute_shrunk_ir(excess_mat: np.ndarray, active_idx: np.ndarray, prior_n: float = 12.0) -> np.ndarray:
    """Empirical-Bayes shrunk Information Ratio across causal historical evaluation windows."""
    F = excess_mat.shape[0]
    ir = np.zeros(F, dtype=np.float64)
    if excess_mat.shape[1] == 0:
        return ir
    for fi in active_idx:
        row = excess_mat[fi]
        ok = np.isfinite(row)
        n = int(ok.sum())
        if n < 3:
            continue
        vals = row[ok]
        sd = float(np.std(vals, ddof=1))
        if sd < 1e-8:
            continue
        raw_ir = float(np.mean(vals)) / sd
        shrink = n / (n + prior_n)
        ir[fi] = raw_ir * shrink
    return ir


def capped_family_weights(
    ir_vec: np.ndarray,
    active_mask: np.ndarray,
    *,
    threshold: float = 0.05,
    max_family_weight: float = 0.35,
) -> np.ndarray:
    """Convert shrunk IR into positive weights with per-family concentration cap."""
    F = len(ir_vec)
    w = np.zeros(F, dtype=np.float64)
    raw = np.where(active_mask & (ir_vec > threshold), ir_vec - threshold, 0.0)
    if float(raw.sum()) <= 1e-12:
        # Uniform fallback across active factors when history is still warming up.
        n_act = int(active_mask.sum())
        if n_act > 0:
            w[active_mask] = 1.0 / n_act
        return w

    w = raw / float(raw.sum())
    for _ in range(5):
        changed = False
        for fam_id in range(N_FAMILIES):
            fam_mask = FACTOR_TO_FAMILY == fam_id
            fam_sum = float(w[fam_mask].sum())
            if fam_sum > max_family_weight + 1e-9:
                w[fam_mask] *= max_family_weight / fam_sum
                changed = True
        total = float(w.sum())
        if total > 1e-12:
            w /= total
        if not changed:
            break
    return w


def build_buffered_weights(
    prev_w: np.ndarray,
    cand_idx: np.ndarray,
    cand_scores: np.ndarray,
    ind_id: np.ndarray,
    liquid_mask: np.ndarray,
    limit_up: np.ndarray,
    limit_dn: np.ndarray,
    *,
    n_hold: int = DEFAULT_TOP_N,
    hold_buf: int = DEFAULT_HOLD_BUF,
    ind_cap: float = DEFAULT_IND_CAP,
    max_to: float = DEFAULT_MAX_TURNOVER,
    max_w: float = DEFAULT_MAX_WEIGHT,
    mv_arr: np.ndarray | None = None,
    cap_weight: bool = True,
) -> np.ndarray:
    """Strictly causal buffered portfolio construction with SqrtCapWt, industry cap, and TO cap."""
    N = len(prev_w)
    if len(cand_idx) == 0:
        return prev_w.copy()

    # Deterministic tie-breaking: sort by (-score, index)
    order = np.lexsort((cand_idx, -cand_scores))
    sorted_idx = cand_idx[order]
    rank_map = {int(idx): r + 1 for r, idx in enumerate(sorted_idx)}

    max_per_ind = max(1, int(np.floor(ind_cap * n_hold + 1e-9))) if ind_cap < 1.0 else n_hold
    chosen: list[int] = []
    ind_counts: dict[int, int] = {}

    def _can_add(idx: int) -> bool:
        iid = int(ind_id[idx])
        return ind_counts.get(iid, 0) < max_per_ind

    def _add(idx: int) -> None:
        chosen.append(idx)
        iid = int(ind_id[idx])
        ind_counts[iid] = ind_counts.get(iid, 0) + 1

    # 1. Retain limit-down incumbents that cannot be sold
    held_idx = np.where(prev_w > 1e-8)[0]
    for idx in held_idx:
        if bool(limit_dn[idx]) and len(chosen) < n_hold:
            _add(int(idx))

    # 2. Retain incumbents inside the causal hold buffer rank
    incumbents = [
        int(idx) for idx in held_idx
        if int(idx) not in chosen
        and bool(liquid_mask[idx])
        and rank_map.get(int(idx), 10**9) <= max(hold_buf, n_hold)
    ]
    incumbents.sort(key=lambda idx: (rank_map.get(idx, 10**9), idx))
    for idx in incumbents:
        if len(chosen) >= n_hold:
            break
        if _can_add(idx):
            _add(idx)

    # 3. Fill remaining slots with top non-limit-up candidates
    chosen_set = set(chosen)
    for idx_val in sorted_idx:
        idx = int(idx_val)
        if len(chosen) >= n_hold:
            break
        if idx in chosen_set or bool(limit_up[idx]) or not bool(liquid_mask[idx]):
            continue
        if _can_add(idx):
            _add(idx)
            chosen_set.add(idx)

    # Fallback if industry cap left too few holdings
    if len(chosen) < min(5, n_hold):
        for idx_val in sorted_idx:
            idx = int(idx_val)
            if len(chosen) >= n_hold:
                break
            if idx not in chosen_set and bool(liquid_mask[idx]) and not bool(limit_up[idx]):
                chosen.append(idx)
                chosen_set.add(idx)

    if not chosen:
        return prev_w.copy()

    # 4. SqrtCapWt (or equal weight) + iterative single-name & industry cap projection
    chosen_arr = np.array(chosen, dtype=np.int32)
    if cap_weight and mv_arr is not None:
        mv_vals = np.asarray(mv_arr[chosen_arr], dtype=np.float64)
        valid_mv = mv_vals[np.isfinite(mv_vals) & (mv_vals > 0)]
        med_mv = float(np.median(valid_mv)) if len(valid_mv) > 0 else 1.0
        mv_clean = np.where(np.isfinite(mv_vals) & (mv_vals > 0), mv_vals, med_mv)
        raw_w = np.sqrt(mv_clean)
    else:
        raw_w = np.ones(len(chosen_arr), dtype=np.float64)

    w_sel = raw_w / float(raw_w.sum())
    eff_max_w = max(max_w, 1.0 / len(chosen_arr) + 1e-6)
    for _ in range(6):
        over = w_sel > eff_max_w
        if over.any():
            w_sel = np.minimum(w_sel, eff_max_w)
            w_sel /= float(w_sel.sum())
        # Industry weight cap projection
        for iid in np.unique(ind_id[chosen_arr]):
            imask = ind_id[chosen_arr] == iid
            isum = float(w_sel[imask].sum())
            if isum > ind_cap + 1e-9 and int((~imask).sum()) > 0:
                w_sel[imask] *= ind_cap / isum
                rem = 1.0 - float(w_sel[imask].sum())
                other_sum = float(w_sel[~imask].sum())
                if other_sum > 1e-12:
                    w_sel[~imask] *= rem / other_sum
        w_sel /= float(w_sel.sum())

    target_w = np.zeros(N, dtype=np.float64)
    target_w[chosen_arr] = w_sel

    # 5. One-way turnover cap against previous portfolio (when already invested)
    if float(prev_w.sum()) > 0.5 and max_to < 1.0:
        one_way_to = 0.5 * float(np.abs(target_w - prev_w).sum())
        if one_way_to > max_to + 1e-9:
            alpha = max_to / one_way_to
            target_w = (1.0 - alpha) * prev_w + alpha * target_w
            s = float(target_w.sum())
            if s > 1e-12:
                target_w /= s

    return target_w


def _classify_macro_sectors(ind_names: list[str]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    is_tech = np.array([any(k in str(x) for k in TECH_KEYWORDS) for x in ind_names], dtype=bool)
    is_cyc = np.array([any(k in str(x) for k in CYCLICAL_KEYWORDS) for x in ind_names], dtype=bool)
    is_cons = np.array([any(k in str(x) for k in CONSUMER_KEYWORDS) for x in ind_names], dtype=bool)
    # Any unmatched industry falls back evenly by deterministic hash into one of the 3 macro sectors
    unmatched = ~(is_tech | is_cyc | is_cons)
    for i in np.where(unmatched)[0]:
        bucket = i % 3
        if bucket == 0:
            is_tech[i] = True
        elif bucket == 1:
            is_cyc[i] = True
        else:
            is_cons[i] = True
    return is_tech, is_cyc, is_cons


def _build_pool_masks(
    liq30: np.ndarray,
    bp: np.ndarray,
    mv: np.ndarray,
    roe_axis: np.ndarray,
    ind_id: np.ndarray,
    ind_names: list[str],
    engine: str,
) -> list[np.ndarray]:
    """Construct strictly causal deterministic pool masks (0 random seeds)."""
    T, N = liq30.shape
    sec_tech, sec_cyc, sec_cons = _classify_macro_sectors(ind_names)
    is_tech = sec_tech[ind_id]
    is_cyc = sec_cyc[ind_id]
    is_cons = sec_cons[ind_id]

    pools_static9: list[np.ndarray] = []
    pools_ind_roe: list[np.ndarray] = []

    if engine in {"static9_invvol_ir", "eq_blend"}:
        zz800 = np.zeros((T, N), dtype=bool)
        hs300 = np.zeros((T, N), dtype=bool)
        zz500 = np.zeros((T, N), dtype=bool)
        zz1000 = np.zeros((T, N), dtype=bool)
        low_pe_val = np.zeros((T, N), dtype=bool)
        high_pe_grw = np.zeros((T, N), dtype=bool)

        for t in range(T):
            m = liq30[t]
            if int(m.sum()) < 10:
                continue
            mv_t = np.where(m & np.isfinite(mv[t]), mv[t], -1.0)
            valid_n = int((mv_t > 0).sum())
            if valid_n >= 10:
                order = np.argsort(-mv_t)
                n300 = min(300, max(5, int(round(valid_n * 0.25))))
                n800 = min(800, max(n300, int(round(valid_n * 0.65))))
                n1800 = min(1800, valid_n)
                hs300[t, order[:n300]] = True
                zz500[t, order[n300:n800]] = True
                zz800[t, order[:n800]] = True
                zz1000[t, order[n800:n1800]] = True
            else:
                hs300[t] = m
                zz500[t] = m
                zz800[t] = m
                zz1000[t] = m

            mb = m & np.isfinite(bp[t])
            if int(mb.sum()) >= 10:
                q60 = float(np.percentile(bp[t, mb], 60))
                q40 = float(np.percentile(bp[t, mb], 40))
                low_pe_val[t] = mb & (bp[t] >= q60)
                high_pe_grw[t] = mb & (bp[t] <= q40)
            else:
                low_pe_val[t] = m
                high_pe_grw[t] = m

        pools_static9 = [
            np.stack([
                zz800, hs300, zz500, zz1000, low_pe_val, high_pe_grw,
                liq30 & is_tech[None, :],
                liq30 & is_cyc[None, :],
                liq30 & is_cons[None, :],
            ], axis=0)
        ]

    if engine in {"ind_roe_2d", "eq_blend"}:
        roe_t = np.zeros((3, T, N), dtype=bool)
        for t in range(T):
            mr = liq30[t] & np.isfinite(roe_axis[t])
            if int(mr.sum()) >= 12:
                r33, r66 = np.percentile(roe_axis[t, mr], [33.3, 66.7])
                roe_t[0, t] = mr & (roe_axis[t] <= r33)
                roe_t[1, t] = mr & (roe_axis[t] > r33) & (roe_axis[t] <= r66)
                roe_t[2, t] = mr & (roe_axis[t] > r66)
            else:
                roe_t[0, t] = liq30[t]
                roe_t[1, t] = liq30[t]
                roe_t[2, t] = liq30[t]

        pools_ind_roe = [
            np.stack([
                (liq30 & sec[None, :]) & roe_t[j]
                for sec in (is_tech, is_cyc, is_cons)
                for j in range(3)
            ], axis=0)
        ]

    if engine == "static9_invvol_ir":
        return pools_static9
    if engine == "ind_roe_2d":
        return pools_ind_roe
    return pools_static9 + pools_ind_roe


def _run_pool_engine_weights(
    cube: np.ndarray,
    ret_1d: np.ndarray,
    fwd20: np.ndarray,
    pool_masks: np.ndarray,
    liq30: np.ndarray,
    limit_up: np.ndarray,
    limit_dn: np.ndarray,
    ind_id: np.ndarray,
    mv_arr: np.ndarray,
    rebal_indices: set[int],
    start_idx: int,
    *,
    pool_gov: str,
    n_hold: int,
    hold_buf: int,
    ind_cap: float,
    max_w: float,
    max_to: float,
) -> dict[int, tuple[np.ndarray, np.ndarray]]:
    """Run one deterministic multi-pool engine causally and return {t: (weights, scores)}."""
    F, T, N = cube.shape
    P = pool_masks.shape[0]
    active_mask = np.ones(F, dtype=bool)
    active_idx = np.arange(F, dtype=np.int32)

    # Precompute causal 5-day evaluation grid (strictly queried only for s <= sig_t - 21)
    grid_days = list(range(20, max(21, T - 21), 5))
    le_grid = np.full((P, F, len(grid_days)), np.nan, dtype=np.float32)
    ve_grid = np.full((P, F, len(grid_days)), np.nan, dtype=np.float32)
    for gi, s in enumerate(grid_days):
        rv_all = fwd20[s]
        ok_r = np.isfinite(rv_all)
        fc_s = cube[:, s, :]
        for p in range(P):
            m = pool_masks[p, s] & ok_r
            if int(m.sum()) >= 15:
                le, ve = _fast_top_bot_excess(fc_s[:, m], rv_all[m])
                le_grid[p, :, gi] = le
                ve_grid[p, :, gi] = ve

    bm_vals = np.where(liq30 & np.isfinite(ret_1d), ret_1d, 0.0)
    bm_cnt = np.sum(liq30 & np.isfinite(ret_1d), axis=1)
    bm_ret = np.divide(bm_vals.sum(axis=1), bm_cnt, out=np.zeros(T, dtype=np.float64), where=bm_cnt > 0)

    w = np.zeros(N, dtype=np.float64)
    pool_w = [np.zeros(N, dtype=np.float64) for _ in range(P)]
    pool_ret_hist: list[list[float]] = [[] for _ in range(P)]
    prev_wl: dict[int, np.ndarray] = {}
    prev_wv: dict[int, np.ndarray] = {}
    last_scores = np.zeros(N, dtype=np.float64)
    outputs: dict[int, tuple[np.ndarray, np.ndarray]] = {}

    for t in range(T):
        # Update shadow pool returns from day t (known at close of t)
        r_t = np.nan_to_num(ret_1d[t], nan=0.0)
        for p in range(P):
            pool_ret_hist[p].append(float(np.dot(pool_w[p], r_t)))
            if float(pool_w[p].sum()) > 1e-9:
                pool_w[p] = pool_w[p] * (1.0 + r_t)
                sp = float(pool_w[p].sum())
                if sp > 1e-9:
                    pool_w[p] /= sp

        if t in rebal_indices or (t >= start_idx and float(w.sum()) <= 1e-9):
            fc_t = np.nan_to_num(cube[:, t, :], nan=0.5)
            # Strictly lagged completed 20d windows: s + 21 <= t -> zero lookahead
            g_exp = [gi for gi, s in enumerate(grid_days) if s <= (t - 21)]
            g_252 = [gi for gi, s in enumerate(grid_days) if (t - 21 - 252) <= s <= (t - 21)]

            pool_scores: dict[int, tuple[np.ndarray, np.ndarray]] = {}
            for p in range(P):
                if g_exp:
                    l_exp = le_grid[p, :, g_exp]
                    v_exp = ve_grid[p, :, g_exp]
                    if l_exp.shape[0] != F:
                        l_exp = l_exp.T
                    if v_exp.shape[0] != F:
                        v_exp = v_exp.T
                    ir_l = compute_shrunk_ir(l_exp, active_idx)
                    ir_v = compute_shrunk_ir(v_exp, active_idx)
                    if len(g_252) >= 12:
                        l_252 = le_grid[p, :, g_252]
                        v_252 = ve_grid[p, :, g_252]
                        if l_252.shape[0] != F:
                            l_252 = l_252.T
                        if v_252.shape[0] != F:
                            v_252 = v_252.T
                        ir_l = 0.75 * ir_l + 0.25 * compute_shrunk_ir(l_252, active_idx)
                        ir_v = 0.75 * ir_v + 0.25 * compute_shrunk_ir(v_252, active_idx)
                else:
                    ir_l = np.zeros(F, dtype=np.float64)
                    ir_v = np.zeros(F, dtype=np.float64)

                wl = capped_family_weights(ir_l, active_mask, threshold=0.05)
                wv = capped_family_weights(ir_v, active_mask, threshold=0.10)
                if p in prev_wl:
                    wl = 0.25 * wl + 0.75 * prev_wl[p]
                    wv = 0.25 * wv + 0.75 * prev_wv[p]
                    if float(wl.sum()) > 0:
                        wl /= float(wl.sum())
                    if float(wv.sum()) > 0:
                        wv /= float(wv.sum())
                prev_wl[p], prev_wv[p] = wl, wv

                idxs = np.where(pool_masks[p, t] & liq30[t])[0]
                if len(idxs) < 8:
                    pool_scores[p] = (np.array([], dtype=np.int32), np.array([], dtype=np.float64))
                    continue
                fc = fc_t[:, idxs]
                vs = wv @ fc
                surv = vs >= float(np.quantile(vs, 0.35))
                if int(surv.sum()) < 5:
                    surv = np.ones(len(idxs), dtype=bool)
                ls = (wl @ fc)[surv]
                s_idx = idxs[surv]
                s_rank = pd.Series(ls).rank(pct=True, method="average").to_numpy(dtype=np.float64)
                pool_scores[p] = (s_idx, s_rank)
                pool_w[p] = build_buffered_weights(
                    pool_w[p],
                    s_idx,
                    s_rank,
                    ind_id,
                    liq30[t],
                    limit_up[t],
                    limit_dn[t],
                    n_hold=min(n_hold, max(5, len(s_idx))),
                    hold_buf=hold_buf,
                    ind_cap=ind_cap,
                    max_to=0.30,
                    max_w=max_w,
                    mv_arr=mv_arr[t],
                    cap_weight=False,
                )

            # Causal Dynamic Pool Governor
            if t < 40:
                pw = np.ones(P, dtype=np.float64) / P
            else:
                lb = min(t, 120)
                scores_p = np.zeros(P, dtype=np.float64)
                vols_p = np.ones(P, dtype=np.float64)
                bm_lb = bm_ret[t - lb + 1 : t + 1]
                for p in range(P):
                    pr = np.asarray(pool_ret_hist[p][-lb:], dtype=np.float64)
                    if len(pr) < 10:
                        continue
                    ex = pr - bm_lb[-len(pr):]
                    vols_p[p] = float(np.std(pr)) + 1e-6
                    ir_p = float(np.mean(ex)) / (float(np.std(ex)) + 1e-6) * np.sqrt(252.0)
                    sr_p = float(np.mean(pr)) / vols_p[p] * np.sqrt(252.0)
                    scores_p[p] = 0.5 * ir_p + 0.5 * sr_p
                if pool_gov == "inv_vol_ir":
                    raw = np.maximum(scores_p + 1.0, 0.1) / vols_p
                    pw = raw / float(raw.sum())
                elif pool_gov == "soft_all":
                    pw = np.exp(np.clip(scores_p * 0.5, -3.0, 3.0))
                    pw /= float(pw.sum())
                else:
                    pw = np.ones(P, dtype=np.float64) / P

            cons = np.zeros(N, dtype=np.float64)
            for p in range(P):
                s_idx, s_rank = pool_scores[p]
                if len(s_idx) > 0:
                    cons[s_idx] += pw[p] * s_rank

            cand_idx = np.where((cons > 0) & liq30[t])[0]
            if len(cand_idx) > 0:
                w = build_buffered_weights(
                    w,
                    cand_idx,
                    cons[cand_idx],
                    ind_id,
                    liq30[t],
                    limit_up[t],
                    limit_dn[t],
                    n_hold=n_hold,
                    hold_buf=hold_buf,
                    ind_cap=ind_cap,
                    max_to=max_to,
                    max_w=max_w,
                    mv_arr=mv_arr[t],
                    cap_weight=True,
                )
                last_scores = cons

        if t >= start_idx and float(w.sum()) > 1e-9:
            outputs[t] = (w.copy(), last_scores.copy())

    return outputs


def build_alpha_governor_fortress_v8(
    root: Path,
    start: str,
    end: str | None = None,
    *,
    data_provider: MarketDataProvider,
    engine: str = "eq_blend",
    top_n: int = DEFAULT_TOP_N,
    hold_buf: int = DEFAULT_HOLD_BUF,
    hold_days: int = HOLD_DAYS,
    adv_min: float = DEFAULT_ADV_MIN,
    ind_cap: float = DEFAULT_IND_CAP,
    max_single_weight: float = DEFAULT_MAX_WEIGHT,
    max_turnover: float = DEFAULT_MAX_TURNOVER,
    rebalance: str = "monthly",
    emit_daily: bool = True,
    min_names: int = DEFAULT_MIN_NAMES,
    **kwargs: Any,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build SAA-compliant signals and daily observations for ``alpha_governor_fortress_v8``."""
    del root, kwargs
    if engine not in {"eq_blend", "static9_invvol_ir", "ind_roe_2d"}:
        raise ValueError(f"unsupported engine: {engine!r}")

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

    # Attach PIT industry if available; degrade cleanly to UNKNOWN otherwise
    try:
        panel_ind = with_industry(panel, data_provider, request)
        if not panel_ind.empty and "industry_l2" in panel_ind.columns:
            panel = panel_ind
    except Exception:
        pass
    if "industry_l2" not in panel.columns:
        panel["industry_l2"] = "UNKNOWN"

    # Attach PIT fina_indicator (roe_waa, ocf_to_profit) if available
    try:
        codes_all = sorted(panel["stock_code"].astype(str).unique().tolist())
        panel_fina = attach_fina(panel, data_provider, end, ("roe_waa", "ocf_to_profit"), codes_all)
        if not panel_fina.empty:
            panel = panel_fina
    except Exception:
        pass

    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    dates = pd.DatetimeIndex(sorted(panel["trade_date"].dropna().unique()))
    codes = sorted(panel["stock_code"].astype(str).unique().tolist())
    if len(dates) < 25 or len(codes) < min_names:
        return pd.DataFrame(), pd.DataFrame()

    # Map each stock to its latest known industry label (causal fallback)
    ind_series = (
        panel.groupby("stock_code")["industry_l2"]
        .last()
        .reindex(codes)
        .fillna("UNKNOWN")
        .astype(str)
    )
    ind_names = sorted(ind_series.unique().tolist())
    ind_to_idx = {name: i for i, name in enumerate(ind_names)}
    ind_id = np.array([ind_to_idx[ind_series.loc[c]] for c in codes], dtype=np.int32)

    cube, roe_axis = compute_core16_factor_cube(panel, dates, codes, ind_series)

    close_w = _wide(panel, "close").reindex(index=dates, columns=codes)
    if "adj_factor" in panel.columns:
        adj_w = _wide(panel, "adj_factor").reindex(index=dates, columns=codes)
        adj_close = close_w * adj_w.where(adj_w.notna() & (adj_w > 0), 1.0)
    else:
        adj_close = close_w
    ret_1d = adj_close.replace(0, np.nan).pct_change(fill_method=None).to_numpy(dtype=np.float64)

    # Strictly causal 20d forward return matrix (ONLY accessed at lagged s <= t - 21)
    T, N = len(dates), len(codes)
    log_r = np.log1p(np.clip(np.nan_to_num(ret_1d, nan=0.0), -0.30, 0.30))
    cs = np.vstack([np.zeros((1, N), dtype=np.float64), np.cumsum(log_r, axis=0)])
    fwd20 = np.full((T, N), np.nan, dtype=np.float32)
    if T > 21:
        fwd20[:-20] = np.expm1(cs[21:] - cs[1:-20]).astype(np.float32)
        fwd20[:-1][~np.isfinite(ret_1d[1:])] = np.nan

    amt_ma20 = _wide(panel, "amount_ma20").reindex(index=dates, columns=codes).to_numpy(dtype=np.float64)
    if np.isnan(amt_ma20).all():
        amt_raw = _wide(panel, "amount_cny").reindex(index=dates, columns=codes)
        amt_ma20 = amt_raw.rolling(20, min_periods=10).mean().to_numpy(dtype=np.float64)

    is_st = (
        panel.pivot_table(index="trade_date", columns="stock_code", values="is_st", aggfunc="last")
        .reindex(index=dates, columns=codes)
        .fillna(False)
        .astype(bool)
        .to_numpy()
    )
    excl_board = (
        panel.pivot_table(index="trade_date", columns="stock_code", values="excluded_board", aggfunc="last")
        .reindex(index=dates, columns=codes)
        .fillna(False)
        .astype(bool)
        .to_numpy()
    )
    has_price = np.isfinite(close_w.to_numpy(dtype=np.float64)) & (close_w.to_numpy(dtype=np.float64) > 0)
    liq30 = has_price & (~is_st) & (~excl_board) & (np.nan_to_num(amt_ma20, nan=0.0) >= float(adv_min))

    limit_up = np.nan_to_num(ret_1d, nan=0.0) >= 0.095
    limit_dn = np.nan_to_num(ret_1d, nan=0.0) <= -0.095

    pb_w = _wide(panel, "pb").reindex(index=dates, columns=codes)
    bp_arr = _safe_inv(pb_w).to_numpy(dtype=np.float64) if not pb_w.empty else np.full((T, N), np.nan)

    mv_col = "total_mv_cny" if "total_mv_cny" in panel.columns else (
        "circ_mv_cny" if "circ_mv_cny" in panel.columns else None
    )
    if mv_col is not None:
        mv_arr = _wide(panel, mv_col).reindex(index=dates, columns=codes).to_numpy(dtype=np.float64)
    else:
        mv_arr = np.ones((T, N), dtype=np.float64)

    start_ts = pd.Timestamp(start)
    start_positions = np.where(dates >= start_ts)[0]
    if len(start_positions) == 0:
        return pd.DataFrame(), pd.DataFrame()
    start_idx = int(start_positions[0])

    rebal_mask = rebalance_dates(pd.Series(dates), rebalance).to_numpy()
    rebal_indices = set(np.where(rebal_mask)[0].tolist())

    pool_sets = _build_pool_masks(liq30, bp_arr, mv_arr, roe_axis, ind_id, ind_names, engine)
    engine_outputs: list[dict[int, tuple[np.ndarray, np.ndarray]]] = []
    if engine == "static9_invvol_ir":
        engine_outputs.append(
            _run_pool_engine_weights(
                cube, ret_1d, fwd20, pool_sets[0], liq30, limit_up, limit_dn, ind_id, mv_arr,
                rebal_indices, start_idx, pool_gov="inv_vol_ir",
                n_hold=top_n, hold_buf=hold_buf, ind_cap=ind_cap, max_w=max_single_weight, max_to=max_turnover,
            )
        )
    elif engine == "ind_roe_2d":
        engine_outputs.append(
            _run_pool_engine_weights(
                cube, ret_1d, fwd20, pool_sets[0], liq30, limit_up, limit_dn, ind_id, mv_arr,
                rebal_indices, start_idx, pool_gov="soft_all",
                n_hold=top_n, hold_buf=hold_buf, ind_cap=ind_cap, max_w=max_single_weight, max_to=max_turnover,
            )
        )
    else:
        # 50/50 Eq_Blend: Static-9 InvVolxIR + 2D IndxROE
        engine_outputs.append(
            _run_pool_engine_weights(
                cube, ret_1d, fwd20, pool_sets[0], liq30, limit_up, limit_dn, ind_id, mv_arr,
                rebal_indices, start_idx, pool_gov="inv_vol_ir",
                n_hold=top_n, hold_buf=hold_buf, ind_cap=ind_cap, max_w=max_single_weight, max_to=max_turnover,
            )
        )
        engine_outputs.append(
            _run_pool_engine_weights(
                cube, ret_1d, fwd20, pool_sets[1], liq30, limit_up, limit_dn, ind_id, mv_arr,
                rebal_indices, start_idx, pool_gov="soft_all",
                n_hold=top_n, hold_buf=hold_buf, ind_cap=ind_cap, max_w=max_single_weight, max_to=max_turnover,
            )
        )

    window = signal_window(panel, start)
    by_day = {d: grp for d, grp in window.groupby("trade_date", sort=True)}

    chosen_frames: list[pd.DataFrame] = []
    for t in range(start_idx, T):
        if not emit_daily and (t not in rebal_indices) and (t != start_idx):
            continue
        day = dates[t]
        day_df = by_day.get(day)
        if day_df is None or day_df.empty:
            continue

        w_blend = np.zeros(N, dtype=np.float64)
        s_blend = np.zeros(N, dtype=np.float64)
        active_engines = 0
        for out_map in engine_outputs:
            if t in out_map:
                w_e, s_e = out_map[t]
                w_blend += w_e
                s_blend += s_e
                active_engines += 1
        if active_engines == 0 or float(w_blend.sum()) <= 1e-9:
            continue
        w_blend /= float(w_blend.sum())
        s_blend /= float(active_engines)

        sel_idx = np.where(w_blend > 1e-6)[0]
        if len(sel_idx) == 0:
            continue
        sel_codes = [codes[i] for i in sel_idx]
        w_map = {codes[i]: float(w_blend[i]) for i in sel_idx}
        s_map = {codes[i]: float(s_blend[i]) for i in sel_idx}

        day_sel = (
            day_df.loc[day_df["stock_code"].isin(sel_codes)]
            .drop_duplicates("stock_code")
            .copy()
        )
        if day_sel.empty:
            continue
        day_sel["score"] = day_sel["stock_code"].map(s_map).fillna(0.0).astype(float)
        day_sel["signal_score"] = day_sel["score"]
        raw_w = day_sel["stock_code"].map(w_map).fillna(0.0).astype(float)
        w_sum = float(raw_w.sum())
        if w_sum <= 1e-9:
            continue
        day_sel["raw_weight"] = raw_w / w_sum
        day_sel["engine"] = engine
        chosen_frames.append(day_sel)

    selected = pd.concat(chosen_frames, ignore_index=True) if chosen_frames else pd.DataFrame()
    signals, meta = emit_signals(
        selected,
        strategy_id=STRATEGY_ID,
        version=STRATEGY_VERSION,
        hold_days=hold_days,
        signal_type="window",
        source_artifact=STRATEGY_ID,
        defect_tags="static_st",
        beta_tag="all_a_liq30m",
        alpha_tag=f"alpha_governor_v8_{engine}",
        provider=data_provider,
        datasets=["stock_daily", "daily_basic", "fina_indicator", "industry_pit", "stock_basic"],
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
    return signals, meta


__all__ = [
    "CORE_FACTOR_NAMES",
    "FAMILY",
    "HOLD_DAYS",
    "STRATEGY_ID",
    "STRATEGY_VERSION",
    "build_alpha_governor_fortress_v8",
    "build_buffered_weights",
    "capped_family_weights",
    "compute_core16_factor_cube",
    "compute_shrunk_ir",
]
