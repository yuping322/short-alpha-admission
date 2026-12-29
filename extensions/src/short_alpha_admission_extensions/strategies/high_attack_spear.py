"""High-Attack Barbell Right-End Spear Strategies (Phase 1-3 QSearch + analysis_v2 Discovery).

Two strictly causal, high-concentration long-only offensive strategies designed for
the right end of a barbell portfolio (target 30%-50%+ bull/structural CAGR, acceptable
-30% to -45% MDD, low correlation < 0.20 to defensive CSI 300 Low-Vol core):

1. ``spear_ps_mainline_attack_v1`` (Spear-1: PS-Revenue-Acceleration + Soft Mainline + Clean Multi-Horizon):
   - 45% ``PS_RevAccel_SmallMid``: ``q_sales_yoy / log1p(ps_ttm)`` + 60d skip-5 momentum + 120d high proximity
   - 30% ``SoftMainline_GrowthLead``: 60d skip-5 + revenue growth + 120d high + 20% soft industry fundamental-momentum bonus
   - 25% ``MultiHorizon_CleanAccel``: ``0.35*z(ret_120_s10) + 0.35*z(ret_60_s5) - 0.30*z(ret_5)`` gated by revenue growth & profit accel

2. ``spear_dualcore_allattack_v1`` (Spear-3: Dual-Core Offensive + Low-Turnover High-ROE + Seasonal PIT PEAD):
   - 35% ``PS_RevAccel_SmallMid`` + 25% ``SoftMainline_GrowthLead`` + 20% ``MultiHorizon_CleanAccel``
   - 20% ``SmallMid_HighROE_LowTurn`` (zero-momentum orthogonal quality-growth pillar)
   - +0.20 seasonal PIT earnings forecast surprise boost during A-share filing months (Jan/Apr/Jul/Aug/Oct)

Portfolio construction (explicitly anti-defensive-trap):
- Top-10 equal-weight, 100% invested, 20-trading-day rebalance cadence.
- NO mandatory industry neutralization; loose 40% single-industry cap (max 4/10 stocks per industry).
- Tail-only extreme crowding circuit breaker (excludes top 5% turnover-spike blow-offs).
- Strict PIT causality: all price/valuation/financial/forecast features known at T close/after-close,
  executed at T+1 open/VWAP with 20d avg amount >= 30M CNY liquidity floor.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from .review_calendar import ReviewCalendar

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider

from .jq_complement_common import (
    apply_pool,
    emit_signals,
    load_price_panel,
    lookback_start,
    mark_tradable_flags,
    universe_codes,
)
from .ortho_multifactor_common import (
    select_buffered_with_industry_cap,
    wide_panel,
)

SPEAR1_ID = "spear_ps_mainline_attack_v1"
SPEAR3_ID = "spear_dualcore_allattack_v1"
SPEAR4_ID = "spear_repurchase_mom_v1"
SPEAR5_ID = "spear_unclosed_gap_v1"
SPEAR6_ID = "spear_small_repurchase_val_rev_v1"
SPEAR7_ID = "spear_small_earnings_catalyst_v1"
SPEAR8_ID = "spear_mainline_follower_v1"
SPEAR9_ID = "spear_inv_ar_inflect_v1"
SPEAR10_ID = "spear_batch5_dual_sleeve_v1"
HOLD_DAYS_30D = 30
STRATEGY_VERSION = "v1"
FAMILY = "high_attack_spear"
HOLD_DAYS = 20
TOP_N = 10
MIN_NAMES = 4
MAX_INDUSTRY_WEIGHT = 0.40
MAX_SINGLE_WEIGHT = 0.15
MIN_AVG_AMOUNT_20D = 30_000_000.0  # 30M CNY
SEASONAL_PEAD_MONTHS = frozenset({1, 4, 7, 8, 10})


def _cs_rank(df: pd.DataFrame) -> pd.DataFrame:
    return df.rank(axis=1, pct=True)


def _cs_z(df: pd.DataFrame) -> pd.DataFrame:
    mean = df.mean(axis=1)
    std = df.std(axis=1).replace(0.0, np.nan)
    return df.sub(mean, axis=0).div(std, axis=0).clip(-3.0, 3.0)


def compute_spear_factor_panels(
    daily: pd.DataFrame,
    *,
    industry_map: dict[str, str] | None = None,
    pead_active_wide: pd.DataFrame | None = None,
) -> dict[str, pd.DataFrame]:
    """Compute strictly causal High-Attack Spear component & composite score panels.

    Required columns in ``daily``: ``trade_date``, ``stock_code``, ``adj_close``, ``adj_high``,
    ``amount``. Optional columns (gracefully degraded if absent): ``ps_ttm``, ``circ_mv``,
    ``turnover_rate_f_pct``, ``q_sales_yoy``, ``d_np_yoy``, ``q_roe``.
    """
    close_col = "adj_close" if "adj_close" in daily.columns else "close"
    high_col = "adj_high" if "adj_high" in daily.columns else ("high" if "high" in daily.columns else close_col)
    close = wide_panel(daily, close_col)
    high = wide_panel(daily, high_col) if high_col in daily.columns else close
    amt_col = "amount_cny" if "amount_cny" in daily.columns else ("amount" if "amount" in daily.columns else None)
    amt = wide_panel(daily, amt_col) if amt_col is not None else pd.DataFrame(MIN_AVG_AMOUNT_20D, index=close.index, columns=close.columns)

    dates = close.index
    syms = list(close.columns)

    def _opt_wide(col: str, default: float = np.nan) -> pd.DataFrame:
        if col in daily.columns:
            return wide_panel(daily, col).reindex(index=dates, columns=syms)
        return pd.DataFrame(default, index=dates, columns=syms, dtype=float)

    ps_ttm = _opt_wide("ps_ttm", 3.0).ffill()
    circ_mv = _opt_wide("circ_mv", np.nan).ffill()
    turn_f = _opt_wide("turnover_rate_f_pct", np.nan)
    q_sales_yoy = _opt_wide("q_sales_yoy", 20.0).ffill()
    d_np_yoy = _opt_wide("d_np_yoy", 5.0).ffill()
    q_roe = _opt_wide("q_roe", 5.0).ffill()
    pe_ttm = _opt_wide("pe_ttm", np.nan).ffill()
    np_yoy = _opt_wide("np_yoy", np.nan).ffill()

    # Strictly causal price-volume features
    ret_5 = close.pct_change(5)
    ret_20 = close.pct_change(20)
    ret_60_s5 = close.shift(5) / close.shift(65) - 1.0
    ret_120_s10 = close.shift(10) / close.shift(130) - 1.0
    prox_120 = close / high.rolling(120, min_periods=40).max()

    turn_20 = turn_f.rolling(20, min_periods=5).mean()
    turn_60 = turn_f.rolling(60, min_periods=15).mean()
    turn_spike = turn_f / turn_60.replace(0.0, np.nan)
    # Tail-only extreme crowding circuit breaker (never suppress normal high-beta upside)
    crowd_ok = (_cs_rank(turn_spike) <= 0.95) | turn_spike.isna()

    mv_pct = _cs_rank(circ_mv)
    mv_smallmid = ((mv_pct >= 0.15) & (mv_pct <= 0.75)) | mv_pct.isna()
    mv_roe_band = ((mv_pct >= 0.15) & (mv_pct <= 0.65)) | mv_pct.isna()

    # Soft non-neutral industry fundamental-momentum bonus (+20% additive rank weight)
    ind_soft_stock = pd.DataFrame(0.5, index=dates, columns=syms, dtype=float)
    if industry_map:
        ind_ser = pd.Series({s: industry_map.get(s, "Unknown") for s in syms})
        ind_rev = q_sales_yoy.clip(-50.0, 200.0).T.groupby(ind_ser).mean().T
        ind_r120 = ret_120_s10.T.groupby(ind_ser).mean().T
        for df_i in (ind_rev, ind_r120):
            if "Unknown" in df_i.columns:
                df_i.drop(columns=["Unknown"], inplace=True)
        if not ind_rev.empty and not ind_r120.empty:
            ind_soft_ind = 0.5 * _cs_rank(ind_rev) + 0.5 * _cs_rank(ind_r120)
            for col in ind_soft_ind.columns:
                members = ind_ser[ind_ser == col].index
                if len(members) > 0:
                    ind_soft_stock[members] = np.repeat(
                        ind_soft_ind[col].values[:, None], len(members), axis=1
                    )

    # Component 1: PS-to-Revenue-Acceleration Small-Mid
    ps_growth = q_sales_yoy.clip(0.0, 300.0) / np.log1p(ps_ttm.clip(0.2, 50.0))
    s_ps_rev = _cs_rank(
        (0.45 * _cs_rank(ps_growth) + 0.30 * _cs_rank(ret_60_s5) + 0.25 * _cs_rank(prox_120))
        .where(mv_smallmid & (q_sales_yoy > 15.0) & (ps_ttm > 0.0) & crowd_ok & (ret_60_s5 > 0.0))
    )

    # Component 2: Soft Mainline Growth Leader
    s_soft_ml = _cs_rank(
        (
            0.35 * _cs_rank(ret_60_s5)
            + 0.25 * _cs_rank(q_sales_yoy.clip(-50.0, 300.0))
            + 0.20 * _cs_rank(prox_120)
            + 0.20 * ind_soft_stock
        ).where(mv_smallmid & crowd_ok & (ret_60_s5 > 0.0))
    )

    # Component 3: Multi-Horizon Clean Acceleration (explicit -ret_5 reversal subtraction)
    s_mh_clean = _cs_rank(
        (0.35 * _cs_z(ret_120_s10) + 0.35 * _cs_z(ret_60_s5) - 0.30 * _cs_z(ret_5))
        .where((q_sales_yoy > 15.0) & (d_np_yoy > 0.0) & crowd_ok)
    )

    # Component 4: Zero-Momentum Small-Mid High-ROE Low-Turnover (Orthogonal Pillar)
    s_roe_lowturn = _cs_rank(
        (
            0.35 * _cs_rank(q_roe.clip(-10.0, 30.0))
            + 0.35 * _cs_rank(q_sales_yoy.clip(-50.0, 300.0))
            + 0.30 * _cs_rank(-turn_20)
        ).where(mv_roe_band & (q_roe > 2.0) & (q_sales_yoy > 15.0))
    )

    # Optional Seasonal PIT PEAD Boost (+0.20 in Jan/Apr/Jul/Aug/Oct)
    if pead_active_wide is not None:
        pead_aligned = pead_active_wide.reindex(index=dates, columns=syms).fillna(0.0)
        is_season = pd.Series(
            [pd.Timestamp(d).month in SEASONAL_PEAD_MONTHS for d in dates], index=dates, dtype=float
        )
        pead_boost = pead_aligned.mul(is_season * 0.20, axis=0)
    else:
        pead_boost = pd.DataFrame(0.0, index=dates, columns=syms, dtype=float)

    spear1_score = (
        0.45 * s_ps_rev.fillna(0.0) + 0.30 * s_soft_ml.fillna(0.0) + 0.25 * s_mh_clean.fillna(0.0)
    ).where(s_ps_rev.notna() | s_soft_ml.notna())

    spear3_score = (
        0.35 * s_ps_rev.fillna(0.0)
        + 0.25 * s_soft_ml.fillna(0.0)
        + 0.20 * s_mh_clean.fillna(0.0)
        + 0.20 * s_roe_lowturn.fillna(0.0)
        + pead_boost
    ).where(s_ps_rev.notna() | s_roe_lowturn.notna())

    amt_20 = amt.rolling(20, min_periods=10).mean()
    open_col = "adj_open" if "adj_open" in daily.columns else ("open" if "open" in daily.columns else None)
    low_col = "adj_low" if "adj_low" in daily.columns else ("low" if "low" in daily.columns else None)
    open_p = wide_panel(daily, open_col) if open_col is not None else close
    low_p = wide_panel(daily, low_col) if low_col is not None else close
    rep_amt = _opt_wide("repurchase_amount", 0.0).fillna(0.0).clip(lower=0.0)
    rep_60 = rep_amt.rolling(60, min_periods=1).sum()
    rep_int = (rep_60 / circ_mv.replace(0.0, np.nan)).where(rep_60 > 0.0)
    spear4_score = _cs_rank(
        (
            0.45 * _cs_rank(rep_int)
            + 0.35 * _cs_rank(prox_120)
            + 0.20 * _cs_rank(q_sales_yoy.clip(-50.0, 300.0))
        ).where((rep_60 > 0.0) & crowd_ok & (prox_120 > 0.80))
    )

    gap_up = open_p / close.shift(1) - 1.0
    is_big_gap = (gap_up >= 0.02) & (close > open_p)
    gap_lvl = open_p.where(is_big_gap).ffill(limit=20)
    unclosed = gap_lvl.notna() & (low_p.rolling(10, min_periods=3).min() >= gap_lvl * 0.97)
    bar_solid = ((close - open_p) / (high - low_p).replace(0.0, np.nan)).clip(-1.0, 1.0)
    solid_20 = bar_solid.rolling(20, min_periods=10).mean()
    spear5_score = _cs_rank(
        (
            0.45 * _cs_rank(solid_20)
            + 0.35 * _cs_rank(prox_120)
            + 0.20 * _cs_rank(ret_60_s5)
        ).where(unclosed & crowd_ok & (ret_60_s5 > 0.0))
    )

    # Spear-6 (v0300 P1): 120d Repurchase Intensity + Small-Mid Cap + Low PS + 20d Reversal
    inv_ps = (1.0 / ps_ttm.where(ps_ttm > 0.0)).clip(upper=2.0)
    inv_pe = (1.0 / pe_ttm.where(pe_ttm > 0.0)).clip(upper=0.5)
    rep_120 = rep_amt.rolling(120, min_periods=1).sum()
    rep_int_120 = (rep_120 / circ_mv.replace(0.0, np.nan)).where(rep_120 > 0.0)
    spear6_score = _cs_rank(
        (
            0.30 * _cs_rank(rep_int_120)
            + 0.30 * _cs_rank(-circ_mv).fillna(0.5)
            + 0.25 * _cs_rank(inv_ps).fillna(0.5)
            + 0.15 * _cs_rank(-ret_20).fillna(0.5)
        ).where((rep_120 > 0.0) & crowd_ok)
    )

    # Spear-7 (v0300 P2): Unified PIT Earnings Catalyst + Small-Mid Cap + Low PS/PE + 20d Reversal
    cat_accel = _cs_rank(d_np_yoy.clip(-200.0, 300.0)).fillna(0.5)
    cat_level = _cs_rank(np_yoy.clip(-100.0, 300.0)).fillna(0.5)
    cat_sig = 0.55 * cat_accel + 0.45 * cat_level
    if pead_active_wide is not None:
        pead_cat = pead_active_wide.reindex(index=dates, columns=syms).fillna(0.0)
        cat_sig = cat_sig + 0.20 * pead_cat
    val_blend = 0.50 * _cs_rank(inv_ps).fillna(0.5) + 0.50 * _cs_rank(inv_pe).fillna(0.5)
    cat_gate = (d_np_yoy > 0.0) | (np_yoy > 15.0)
    spear7_score = _cs_rank(
        (
            0.30 * cat_sig
            + 0.30 * _cs_rank(-circ_mv).fillna(0.5)
            + 0.25 * val_blend
            + 0.15 * _cs_rank(-ret_20).fillna(0.5)
        ).where(cat_gate & crowd_ok)
    )


    # Spear-8 (Batch 5 Direction 4 Champion): Mainline Leader-Follower Fundamental Diffusion
    # Top-20% 60d-momentum industries -> unbroken (ret_60 > 0 & prox_120 > 0.78) relative laggard
    # vs 95th-percentile industry leader (ind_lead_60 - ret_60 > 0) + q_sales_yoy > 15% + low turnover crowding
    ret_60 = close.pct_change(60)
    turn_crowd_85 = (_cs_rank(turn_20) <= 0.85) | turn_20.isna()
    ind_mom60_stock = pd.DataFrame(np.nan, index=dates, columns=syms, dtype=float)
    ind_lead60_stock = pd.DataFrame(np.nan, index=dates, columns=syms, dtype=float)
    if industry_map:
        ind_ser8 = pd.Series({s: industry_map.get(s, "Unknown") for s in syms})
        for ind_name, members in ind_ser8.groupby(ind_ser8).groups.items():
            if ind_name == "Unknown":
                continue
            cols = list(members)
            if len(cols) < 2:
                continue
            sub = ret_60[cols]
            med = sub.median(axis=1)
            q95 = sub.quantile(0.95, axis=1)
            ind_mom60_stock[cols] = np.repeat(med.to_numpy()[:, None], len(cols), axis=1)
            ind_lead60_stock[cols] = np.repeat(q95.to_numpy()[:, None], len(cols), axis=1)
    ind_mom60_rank = _cs_rank(ind_mom60_stock)
    laggard_gap = ind_lead60_stock - ret_60
    spear8_gate = (
        (ind_mom60_rank >= 0.80)
        & (laggard_gap > 0.0)
        & (ret_60 > 0.0)
        & (prox_120 > 0.78)
        & (q_sales_yoy > 15.0)
        & turn_crowd_85
    )
    # v2 hotfix: align with factor-compute ha_mainline_follower_revgrowth v2 sign fix
    # (negate raw laggard composite before cross-sectional ranking so near-leaders + active turnover lead).
    _spear8_raw = (
        0.30 * _cs_rank(laggard_gap.where(spear8_gate))
        + 0.30 * _cs_rank(q_sales_yoy.clip(-50.0, 300.0).where(spear8_gate))
        + 0.20 * _cs_rank(prox_120.where(spear8_gate))
        + 0.20 * _cs_rank((-turn_20).where(spear8_gate)).fillna(0.5)
    )
    spear8_score = _cs_rank((-_spear8_raw).where(spear8_gate))

    # --- Spear-9: Batch 5 Direction 1 Champion (Balance Sheet Active Restocking x AR Quality Inflection) ---
    inv_rev_yoy = _opt_wide("inv_rev_yoy")
    ar_rev_yoy = _opt_wide("ar_rev_yoy")
    if inv_rev_yoy.isna().all().all() and "inventory" in daily.columns and "operating_revenue" in daily.columns:
        _inv = _opt_wide("inventory")
        _rev = _opt_wide("operating_revenue").where(lambda s: s > 0.0)
        _inv_r = _inv / _rev
        inv_rev_yoy = _inv_r - _inv_r.shift(252)
    if ar_rev_yoy.isna().all().all() and "accounts_receivable" in daily.columns and "operating_revenue" in daily.columns:
        _ar = _opt_wide("accounts_receivable")
        _rev = _opt_wide("operating_revenue").where(lambda s: s > 0.0)
        _ar_r = _ar / _rev
        ar_rev_yoy = _ar_r - _ar_r.shift(252)

    mv_pct = _cs_rank(circ_mv)
    mv_smallmid = ((mv_pct >= 0.05) & (mv_pct <= 0.70)) | mv_pct.isna()
    spear9_gate = (
        mv_smallmid
        & turn_crowd_85
        & (q_sales_yoy > 15.0)
        & ar_rev_yoy.notna()
        & (ar_rev_yoy <= 0.02)
        & inv_rev_yoy.notna()
        & (ret_60_s5 > 0.0)
        & prox_120.notna()
    )
    spear9_score = (
        0.30 * _cs_rank(inv_rev_yoy.where(spear9_gate))
        + 0.20 * _cs_rank((-ar_rev_yoy).where(spear9_gate))
        + 0.25 * _cs_rank(ret_60_s5.where(spear9_gate))
        + 0.25 * _cs_rank(prox_120.where(spear9_gate))
    ).where(spear9_gate)

    return {
        "spear1_score": spear1_score,
        "spear4_score": spear4_score,
        "spear5_score": spear5_score,
        "spear6_score": spear6_score,
        "spear7_score": spear7_score,
        "spear8_score": spear8_score,
        "spear9_score": spear9_score,
        "spear3_score": spear3_score,
        "amt_20": amt_20,
        "s_ps_rev": s_ps_rev,
        "s_soft_ml": s_soft_ml,
        "s_mh_clean": s_mh_clean,
        "s_roe_lowturn": s_roe_lowturn,
    }


def _merge_pit_fina_indicator(
    daily: pd.DataFrame,
    fina: pd.DataFrame,
) -> tuple[pd.DataFrame, dict[str, object]]:
    """Strictly causal PIT as-of merge of fina_indicator (pub_date <= trade_date)."""
    diag: dict[str, object] = {"fina_rows": int(len(fina)) if fina is not None else 0, "rev_growth_col": None}
    if fina is None or fina.empty or "pub_date" not in fina.columns:
        return daily, diag

    work = fina.copy()
    work["pub_date"] = pd.to_datetime(work["pub_date"], errors="coerce")
    work = work.dropna(subset=["stock_code", "pub_date"]).copy()
    if work.empty:
        return daily, diag

    sort_cols = ["stock_code", "pub_date"] + (["stat_date"] if "stat_date" in work.columns else [])
    work = work.sort_values(sort_cols)

    # Revenue growth column priority: q_sales_yoy -> tr_yoy -> or_yoy -> netprofit_yoy
    rev_col = next((c for c in ("q_sales_yoy", "tr_yoy", "or_yoy", "netprofit_yoy") if c in work.columns and work[c].notna().any()), None)
    diag["rev_growth_col"] = rev_col
    if rev_col is not None:
        work["q_sales_yoy"] = pd.to_numeric(work[rev_col], errors="coerce")

    if "netprofit_yoy" in work.columns:
        work["np_yoy"] = pd.to_numeric(work["netprofit_yoy"], errors="coerce")
        work["d_np_yoy"] = work.groupby("stock_code", sort=False)["np_yoy"].diff()

    roe_col = next((c for c in ("roe_waa", "roe") if c in work.columns and work[c].notna().any()), None)
    if roe_col is not None:
        work["q_roe"] = pd.to_numeric(work[roe_col], errors="coerce")

    feat_cols = [c for c in ("q_sales_yoy", "np_yoy", "d_np_yoy", "q_roe") if c in work.columns]
    if not feat_cols:
        return daily, diag

    # Deduplicate same-day publications keeping latest stat_date
    pit = work.drop_duplicates(["stock_code", "pub_date"], keep="last")[["stock_code", "pub_date", *feat_cols]].copy()
    pit = pit.sort_values(["pub_date", "stock_code"]).reset_index(drop=True)

    left = daily.copy()
    left["trade_date"] = pd.to_datetime(left["trade_date"], errors="coerce")
    left = left.sort_values(["trade_date", "stock_code"]).reset_index(drop=True)
    # Drop pre-existing columns if caller didn't supply them, avoiding _x/_y collisions
    overlap = [c for c in feat_cols if c in left.columns]
    if overlap:
        left = left.drop(columns=overlap)

    merged = pd.merge_asof(
        left,
        pit,
        left_on="trade_date",
        right_on="pub_date",
        by="stock_code",
        direction="backward",
        allow_exact_matches=True,
    ).drop(columns=["pub_date"], errors="ignore")
    return merged, diag


def _merge_pit_balance_income(
    daily: pd.DataFrame,
    balance: pd.DataFrame | None,
    income: pd.DataFrame | None,
) -> tuple[pd.DataFrame, dict[str, object]]:
    """Strictly causal PIT report-date YoY merge of financial_balance & financial_income.

    Computes ``inv_rev_yoy`` and ``ar_rev_yoy`` by matching each fiscal period ``stat_date``
    with the same fiscal period 1 year earlier (strictly requiring prior ``pub_date <= current pub_date``),
    then performs backward as-of merge onto ``daily`` on ``pub_date <= trade_date``.
    """
    diag: dict[str, object] = {
        "financial_balance_rows": int(len(balance)) if balance is not None else 0,
        "financial_income_rows": int(len(income)) if income is not None else 0,
        "inv_ar_yoy_rows": 0,
    }
    if balance is None or balance.empty or income is None or income.empty:
        return daily, diag

    b = balance.copy()
    i = income.copy()
    for df in (b, i):
        df["pub_date"] = pd.to_datetime(df["pub_date"], errors="coerce")
        df["stat_date"] = pd.to_datetime(df["stat_date"], errors="coerce")
    b = b.dropna(subset=["stock_code", "pub_date", "stat_date"]).copy()
    i = i.dropna(subset=["stock_code", "pub_date", "stat_date"]).copy()
    if b.empty or i.empty:
        return daily, diag

    b["inventory"] = pd.to_numeric(b.get("inventory"), errors="coerce")
    b["accounts_receivable"] = pd.to_numeric(b.get("accounts_receivable"), errors="coerce")
    i["operating_revenue"] = pd.to_numeric(i.get("operating_revenue"), errors="coerce")

    b = b.sort_values(["stock_code", "stat_date", "pub_date"]).drop_duplicates(["stock_code", "stat_date"], keep="last")
    i = i.sort_values(["stock_code", "stat_date", "pub_date"]).drop_duplicates(["stock_code", "stat_date"], keep="last")

    stmt = b[["stock_code", "stat_date", "pub_date", "inventory", "accounts_receivable"]].merge(
        i[["stock_code", "stat_date", "pub_date", "operating_revenue"]],
        on=["stock_code", "stat_date"],
        how="inner",
        suffixes=("_bal", "_inc"),
    )
    if stmt.empty:
        return daily, diag

    stmt["pub_date"] = stmt[["pub_date_bal", "pub_date_inc"]].max(axis=1)
    rev_pos = stmt["operating_revenue"].where(stmt["operating_revenue"] > 0.0)
    stmt["inv_rev"] = stmt["inventory"] / rev_pos
    stmt["ar_rev"] = stmt["accounts_receivable"] / rev_pos
    stmt["prev_stat_date"] = stmt["stat_date"] - pd.DateOffset(years=1)

    prev = stmt[["stock_code", "stat_date", "pub_date", "inv_rev", "ar_rev", "operating_revenue"]].rename(
        columns={
            "stat_date": "prev_stat_date",
            "pub_date": "prev_pub_date",
            "inv_rev": "prev_inv_rev",
            "ar_rev": "prev_ar_rev",
            "operating_revenue": "prev_operating_revenue",
        }
    )
    joined = stmt.merge(prev, on=["stock_code", "prev_stat_date"], how="left")
    causal_prev = joined["prev_pub_date"].notna() & (joined["prev_pub_date"] <= joined["pub_date"])
    joined["inv_rev_yoy"] = np.where(causal_prev, joined["inv_rev"] - joined["prev_inv_rev"], np.nan)
    joined["ar_rev_yoy"] = np.where(causal_prev, joined["ar_rev"] - joined["prev_ar_rev"], np.nan)
    joined["rev_yoy_inc"] = np.where(
        causal_prev & (joined["prev_operating_revenue"] > 0.0),
        (joined["operating_revenue"] / joined["prev_operating_revenue"] - 1.0) * 100.0,
        np.nan,
    )
    diag["inv_ar_yoy_rows"] = int(joined["inv_rev_yoy"].notna().sum())

    feat_cols = ["inventory", "accounts_receivable", "operating_revenue", "inv_rev_yoy", "ar_rev_yoy", "rev_yoy_inc"]
    pit = (
        joined.sort_values(["stock_code", "pub_date", "stat_date"])
        .drop_duplicates(["stock_code", "pub_date"], keep="last")[["stock_code", "pub_date", *feat_cols]]
        .sort_values(["pub_date", "stock_code"])
        .reset_index(drop=True)
    )

    left = daily.copy()
    left["trade_date"] = pd.to_datetime(left["trade_date"], errors="coerce")
    left = left.sort_values(["trade_date", "stock_code"]).reset_index(drop=True)
    overlap = [c for c in feat_cols if c in left.columns]
    if overlap:
        left = left.drop(columns=overlap)

    merged = pd.merge_asof(
        left,
        pit,
        left_on="trade_date",
        right_on="pub_date",
        by="stock_code",
        direction="backward",
        allow_exact_matches=True,
    ).drop(columns=["pub_date"], errors="ignore")

    if "q_sales_yoy" not in merged.columns:
        merged["q_sales_yoy"] = merged["rev_yoy_inc"]
    else:
        merged["q_sales_yoy"] = merged["q_sales_yoy"].combine_first(merged["rev_yoy_inc"])
    return merged, diag


def _build_spear_signals(
    root: Path,
    *,
    strategy_id: str,
    score_key: str,
    alpha_tag: str,
    start: str,
    end: str | None = None,
    provider: MarketDataProvider | None = None,
    pool: str = "all_a",
    top_n: int = TOP_N,
    hold_days: int = HOLD_DAYS,
    max_industry_weight: float = MAX_INDUSTRY_WEIGHT,
    min_avg_amount_20d: float = MIN_AVG_AMOUNT_20D,
    emit_daily: bool = False,
    review_calendar: ReviewCalendar | None = None,
) -> tuple[pd.DataFrame, dict]:
    if provider is None:
        raise ValueError("provider is required for high_attack_spear strategy builder")

    win_start = lookback_start(start, 220)
    win_end = end
    needs_fundamental = score_key in {"spear1_score", "spear3_score", "spear4_score", "spear6_score", "spear7_score", "spear8_score", "spear9_score", "spear10_dual"}
    needs_balance_income = score_key in {"spear9_score", "spear10_dual"}
    needs_repurchase = score_key in {"spear4_score", "spear6_score"}

    # Full A is defined by each day's stock bars, not a CSI membership snapshot.
    if pool == "all_a":
        codes: list[str] = []
        membership = pd.DataFrame()
    else:
        codes, membership = universe_codes(provider, pool, win_start, win_end)
    daily, req = load_price_panel(
        provider,
        start,
        end,
        stock_codes=codes,
        lookback_days=220,
        require_basics=needs_fundamental,
    )
    if daily.empty:
        return pd.DataFrame(), pd.DataFrame()

    diagnostics: dict[str, object] = {}
    datasets: list[str] = ["stock_daily"]
    if needs_fundamental:
        if "circ_mv" not in daily.columns and "circ_mv_cny" in daily.columns:
            daily["circ_mv"] = pd.to_numeric(daily["circ_mv_cny"], errors="coerce")
        diagnostics["daily_basic_rows"] = int(daily["circ_mv"].notna().sum()) if "circ_mv" in daily.columns else 0
        datasets.append("daily_basic")

    # 2. Load PIT industry mapping (industry_pit -> fallback stock_basic)
    industry_map: dict[str, str] = {}
    ind_pit = provider.read("industry_pit", req)
    diagnostics["industry_pit_rows"] = int(len(ind_pit)) if ind_pit is not None else 0
    if ind_pit is not None and not ind_pit.empty and "industry_l2" in ind_pit.columns:
        ind_sorted = ind_pit.sort_values("trade_date").drop_duplicates("stock_code", keep="last")
        industry_map = ind_sorted.set_index("stock_code")["industry_l2"].fillna("Unknown").to_dict()
        datasets.append("industry_pit")
    else:
        sb = provider.read("stock_basic", DataRequest.build(stock_codes=codes))
        if sb is not None and not sb.empty and "industry" in sb.columns:
            industry_map = sb.drop_duplicates("stock_code").set_index("stock_code")["industry"].fillna("Unknown").to_dict()
            datasets.append("stock_basic")

    # 3. Load PIT fina_indicator (extended 400d lookback so quarterly pub_date forward-fill is complete)
    if needs_fundamental:
        fina_start = (pd.Timestamp(win_start) - pd.Timedelta(days=400)).strftime("%Y-%m-%d")
        fina = provider.read("fina_indicator", DataRequest.build(start=fina_start, end=win_end, stock_codes=codes))
        daily, fina_diag = _merge_pit_fina_indicator(daily, fina)
        diagnostics.update(fina_diag)
        datasets.append("fina_indicator")

    # 3b. Load PIT financial_balance & financial_income (Spear-9 / Spear-10)
    if needs_balance_income:
        stmt_start = (pd.Timestamp(win_start) - pd.Timedelta(days=760)).strftime("%Y-%m-%d")
        stmt_req = DataRequest.build(start=stmt_start, end=win_end, stock_codes=codes)
        bal = provider.read("financial_balance", stmt_req)
        inc = provider.read("financial_income", stmt_req)
        daily, bal_diag = _merge_pit_balance_income(daily, bal, inc)
        diagnostics.update(bal_diag)
        datasets.extend(["financial_balance", "financial_income"])

    # 4. Load PIT repurchase announcements (Spear-4 only)
    if needs_repurchase:
        rep = provider.read("repurchase", req)
        diagnostics["repurchase_rows"] = int(len(rep)) if rep is not None else 0
        if rep is not None and not rep.empty and "repurchase_amount" in rep.columns:
            rep_work = rep[["trade_date", "stock_code", "repurchase_amount"]].copy()
            rep_work["trade_date"] = pd.to_datetime(rep_work["trade_date"], errors="coerce")
            rep_work["repurchase_amount"] = pd.to_numeric(rep_work["repurchase_amount"], errors="coerce").fillna(0.0).clip(lower=0.0)
            rep_work = rep_work.groupby(["trade_date", "stock_code"], as_index=False)["repurchase_amount"].sum()
            daily = daily.merge(rep_work, on=["trade_date", "stock_code"], how="left")
            daily["repurchase_amount"] = daily["repurchase_amount"].fillna(0.0)
        else:
            daily["repurchase_amount"] = 0.0
        datasets.append("repurchase")

    daily = apply_pool(daily, membership)
    daily = mark_tradable_flags(daily, provider)

    panels = compute_spear_factor_panels(daily, industry_map=industry_map)
    amt_20_wide = panels["amt_20"]
    is_dual_sleeve = (score_key == "spear10_dual")
    score_wide = None if is_dual_sleeve else panels[score_key]

    trade_dates = sorted(daily["trade_date"].unique())
    eval_dates = [d for d in trade_dates if str(d)[:10] >= str(start)[:10] and (end is None or str(d)[:10] <= str(end)[:10])]

    def _pick_single_sleeve(day_df: pd.DataFrame, s_wide: pd.DataFrame, ts_key: pd.Timestamp) -> tuple[dict[str, float], dict[str, float]]:
        if ts_key not in s_wide.index:
            return {}, {}
        tmp = day_df.copy()
        tmp["score"] = tmp["stock_code"].map(s_wide.loc[ts_key])
        tmp["amt_20"] = tmp["stock_code"].map(amt_20_wide.loc[ts_key])
        tmp["industry"] = tmp["stock_code"].map(industry_map).fillna("Unknown")
        cand = tmp[tmp["score"].notna() & (tmp["amt_20"] >= float(min_avg_amount_20d))].copy()
        if "excluded_board" in cand.columns:
            cand = cand[~cand["excluded_board"].fillna(False).astype(bool)]
        if "is_st" in cand.columns:
            cand = cand[~cand["is_st"].fillna(False).astype(bool)]
        if len(cand) < MIN_NAMES:
            return {}, {}
        cand_idx = cand.drop_duplicates("stock_code").set_index("stock_code")
        chosen_codes, chosen_scores, _ = select_buffered_with_industry_cap(
            cand_idx["score"],
            set(),
            industry=cand_idx["industry"],
            top_n=top_n,
            exit_rank=top_n,
            min_names=MIN_NAMES,
            max_industry_weight=max_industry_weight,
            max_single_weight=MAX_SINGLE_WEIGHT,
        )
        if not chosen_codes:
            return {}, {}
        w_eq = 1.0 / float(len(chosen_codes))
        return {str(c): w_eq for c in chosen_codes}, {str(k): float(v) for k, v in chosen_scores.items()}

    chosen_frames: list[pd.DataFrame] = []
    active_weights: dict[str, float] = {}
    active_scores: dict[str, float] = {}

    for idx_d, td in enumerate(eval_dates):
        should_refresh = (
            review_calendar.due(td, int(hold_days)) if review_calendar is not None
            else idx_d % max(1, int(hold_days)) == 0
        )
        day_df = daily.loc[daily["trade_date"] == td].copy()
        if day_df.empty:
            continue

        if should_refresh or (review_calendar is None and not active_weights):
            ts_key = pd.Timestamp(td)
            if is_dual_sleeve:
                w1, sc1 = _pick_single_sleeve(day_df, panels["spear8_score"], ts_key)
                w2, sc2 = _pick_single_sleeve(day_df, panels["spear9_score"], ts_key)
                combined_w: dict[str, float] = {}
                combined_sc: dict[str, float] = {}
                if w1 and w2:
                    for c, w in w1.items():
                        combined_w[c] = combined_w.get(c, 0.0) + 0.5 * w
                        combined_sc[c] = max(combined_sc.get(c, -1e9), sc1.get(c, 0.0))
                    for c, w in w2.items():
                        combined_w[c] = combined_w.get(c, 0.0) + 0.5 * w
                        combined_sc[c] = max(combined_sc.get(c, -1e9), sc2.get(c, 0.0))
                elif w1:
                    combined_w, combined_sc = w1, sc1
                elif w2:
                    combined_w, combined_sc = w2, sc2
                if combined_w:
                    active_weights = combined_w
                    active_scores = combined_sc
            else:
                assert score_wide is not None
                w_sel, sc_sel = _pick_single_sleeve(day_df, score_wide, ts_key)
                if w_sel:
                    active_weights = w_sel
                    active_scores = sc_sel

        if not active_weights or (not emit_daily and not should_refresh):
            continue

        day_sel = day_df.loc[day_df["stock_code"].isin(active_weights)].drop_duplicates("stock_code").copy()
        if day_sel.empty:
            continue
        day_sel["score"] = day_sel["stock_code"].map(active_scores).fillna(0.0).astype(float)
        raw_w = day_sel["stock_code"].map(active_weights).fillna(0.0).astype(float)
        tot_w = float(raw_w.sum())
        day_sel["raw_weight"] = raw_w / tot_w if tot_w > 0.0 else (1.0 / float(len(day_sel)))
        chosen_frames.append(day_sel)

    selected = pd.concat(chosen_frames, ignore_index=True) if chosen_frames else pd.DataFrame()
    signals, meta = emit_signals(
        selected,
        strategy_id=strategy_id,
        version=STRATEGY_VERSION,
        hold_days=hold_days,
        signal_type="window",
        source_artifact=strategy_id,
        defect_tags="high_attack_barbell_right_end",
        beta_tag=pool,
        alpha_tag=alpha_tag,
        provider=provider,
        datasets=datasets,
    )
    if not signals.empty:
        signals["entry_model"] = "next_open"
        signals["tranche_divisor"] = int(hold_days) if emit_daily else 1
    if isinstance(meta, pd.DataFrame):
        meta.attrs["data_diagnostics"] = diagnostics
    return signals, meta


def build_spear_ps_mainline_attack(
    root: Path,
    start: str,
    end: str | None = None,
    *,
    data_provider: MarketDataProvider | None = None,
    provider: MarketDataProvider | None = None,
    **kwargs,
) -> tuple[pd.DataFrame, dict]:
    return _build_spear_signals(
        root,
        strategy_id=SPEAR1_ID,
        score_key="spear1_score",
        alpha_tag="ps_revaccel_softmainline_mhclean",
        start=start,
        end=end,
        provider=data_provider if data_provider is not None else provider,
        **kwargs,
    )


def build_spear_dualcore_allattack(
    root: Path,
    start: str,
    end: str | None = None,
    *,
    data_provider: MarketDataProvider | None = None,
    provider: MarketDataProvider | None = None,
    **kwargs,
) -> tuple[pd.DataFrame, dict]:
    return _build_spear_signals(
        root,
        strategy_id=SPEAR3_ID,
        score_key="spear3_score",
        alpha_tag="dualcore_ps_mainline_roelowturn_pead",
        start=start,
        end=end,
        provider=data_provider if data_provider is not None else provider,
        **kwargs,
    )


def build_spear_repurchase_mom(
    root: Path,
    start: str,
    end: str | None = None,
    *,
    data_provider: MarketDataProvider | None = None,
    provider: MarketDataProvider | None = None,
    **kwargs,
) -> tuple[pd.DataFrame, dict]:
    return _build_spear_signals(
        root,
        strategy_id=SPEAR4_ID,
        score_key="spear4_score",
        alpha_tag="ha_repurchase_intensity_mom",
        start=start,
        end=end,
        provider=data_provider if data_provider is not None else provider,
        **kwargs,
    )


def build_spear_unclosed_gap(
    root: Path,
    start: str,
    end: str | None = None,
    *,
    data_provider: MarketDataProvider | None = None,
    provider: MarketDataProvider | None = None,
    **kwargs,
) -> tuple[pd.DataFrame, dict]:
    return _build_spear_signals(
        root,
        strategy_id=SPEAR5_ID,
        score_key="spear5_score",
        alpha_tag="ha_unclosed_gap_solidbar",
        start=start,
        end=end,
        provider=data_provider if data_provider is not None else provider,
        **kwargs,
    )


def build_spear_small_repurchase_val_rev(
    root: Path,
    start: str,
    end: str | None = None,
    *,
    data_provider: MarketDataProvider | None = None,
    provider: MarketDataProvider | None = None,
    **kwargs,
) -> tuple[pd.DataFrame, dict]:
    return _build_spear_signals(
        root,
        strategy_id=SPEAR6_ID,
        score_key="spear6_score",
        alpha_tag="ha_small_repurchase_val_rev_120d",
        start=start,
        end=end,
        provider=data_provider if data_provider is not None else provider,
        **kwargs,
    )


def build_spear_small_earnings_catalyst(
    root: Path,
    start: str,
    end: str | None = None,
    *,
    data_provider: MarketDataProvider | None = None,
    provider: MarketDataProvider | None = None,
    **kwargs,
) -> tuple[pd.DataFrame, dict]:
    return _build_spear_signals(
        root,
        strategy_id=SPEAR7_ID,
        score_key="spear7_score",
        alpha_tag="ha_small_earnings_catalyst_val_rev",
        start=start,
        end=end,
        provider=data_provider if data_provider is not None else provider,
        **kwargs,
    )




def build_spear_mainline_follower(
    root: Path,
    start: str,
    end: str | None = None,
    *,
    data_provider: MarketDataProvider | None = None,
    provider: MarketDataProvider | None = None,
    **kwargs,
) -> tuple[pd.DataFrame, dict]:
    return _build_spear_signals(
        root,
        strategy_id=SPEAR8_ID,
        score_key="spear8_score",
        alpha_tag="ha_mainline_follower_revgrowth",
        start=start,
        end=end,
        provider=data_provider if data_provider is not None else provider,
        **kwargs,
    )


def build_spear_inv_ar_inflect(
    root: Path,
    start: str,
    end: str | None = None,
    *,
    data_provider: MarketDataProvider | None = None,
    provider: MarketDataProvider | None = None,
    hold_days: int = HOLD_DAYS_30D,
    **kwargs,
) -> tuple[pd.DataFrame, dict]:
    return _build_spear_signals(
        root,
        strategy_id=SPEAR9_ID,
        score_key="spear9_score",
        alpha_tag="ha_inv_ar_reportdate_yoy",
        start=start,
        end=end,
        hold_days=hold_days,
        provider=data_provider if data_provider is not None else provider,
        **kwargs,
    )


def build_spear_batch5_dual_sleeve(
    root: Path,
    start: str,
    end: str | None = None,
    *,
    data_provider: MarketDataProvider | None = None,
    provider: MarketDataProvider | None = None,
    hold_days: int = HOLD_DAYS_30D,
    **kwargs,
) -> tuple[pd.DataFrame, dict]:
    return _build_spear_signals(
        root,
        strategy_id=SPEAR10_ID,
        score_key="spear10_dual",
        alpha_tag="ha_batch5_dual_sleeve_50_50",
        start=start,
        end=end,
        hold_days=hold_days,
        provider=data_provider if data_provider is not None else provider,
        **kwargs,
    )


SPECS = (
    (SPEAR1_ID, build_spear_ps_mainline_attack, FAMILY),
    (SPEAR3_ID, build_spear_dualcore_allattack, FAMILY),
    (SPEAR4_ID, build_spear_repurchase_mom, FAMILY),
    (SPEAR5_ID, build_spear_unclosed_gap, FAMILY),
    (SPEAR6_ID, build_spear_small_repurchase_val_rev, FAMILY),
    (SPEAR7_ID, build_spear_small_earnings_catalyst, FAMILY),
    (SPEAR8_ID, build_spear_mainline_follower, FAMILY),
    (SPEAR9_ID, build_spear_inv_ar_inflect, FAMILY),
    (SPEAR10_ID, build_spear_batch5_dual_sleeve, FAMILY),
)
