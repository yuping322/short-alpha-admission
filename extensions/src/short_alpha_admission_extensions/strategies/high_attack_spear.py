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

from .spear_history import (
    merge_indicator as _merge_pit_fina_indicator,
    merge_statements as _merge_pit_balance_income,
    industry_asof as _industry_asof,
    financial_history as _financial_history,
    attach_repurchase as _attach_repurchase,
    confirmed_gap as _confirmed_gap,
)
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
    # Enforce HFQ adjusted OHLC when adj_factor is available to prevent ex-div false gaps.
    if "adj_close" not in daily.columns and "adj_factor" in daily.columns:
        af_s = pd.to_numeric(daily["adj_factor"], errors="coerce")
        needs_adj = any(
            raw_c in daily.columns and adj_c not in daily.columns
            for raw_c, adj_c in (("open", "adj_open"), ("high", "adj_high"), ("low", "adj_low"), ("close", "adj_close"))
        )
        if needs_adj:
            daily = daily.copy()
            for raw_c, adj_c in (("open", "adj_open"), ("high", "adj_high"), ("low", "adj_low"), ("close", "adj_close")):
                if raw_c in daily.columns and adj_c not in daily.columns:
                    daily[adj_c] = pd.to_numeric(daily[raw_c], errors="coerce") * af_s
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
    q_sales_yoy = _opt_wide("q_sales_yoy")
    d_np_yoy = _opt_wide("d_np_yoy")
    q_roe = _opt_wide("q_roe")
    pe_ttm = _opt_wide("pe_ttm", np.nan).ffill()
    np_yoy = _opt_wide("np_yoy")

    # Strictly causal price-volume features
    ret_5 = close.pct_change(5)
    ret_20 = close.pct_change(20)
    ret_60_s5 = close.shift(5) / close.shift(65) - 1.0
    ret_120_s10 = close.shift(10) / close.shift(130) - 1.0
    prox_120 = close / high.rolling(120, min_periods=40).max()

    turn_20 = turn_f.rolling(20, min_periods=5).mean()
    turn_60 = turn_f.rolling(60, min_periods=15).mean()
    turn_spike = turn_f / turn_60.replace(0.0, np.nan)
    # Fallback to causal amount/amount_60d crowding proxy when turnover_rate_f is entirely absent.
    if turn_spike.notna().sum().sum() == 0:
        amt_60 = amt.rolling(60, min_periods=15).mean()
        turn_spike = amt / amt_60.replace(0.0, np.nan)
    # Tail-only extreme crowding circuit breaker (never suppress normal high-beta upside)
    crowd_ok = (_cs_rank(turn_spike) <= 0.95) | turn_spike.isna()

    mv_pct = _cs_rank(circ_mv)
    mv_smallmid = ((mv_pct >= 0.15) & (mv_pct <= 0.75)) | mv_pct.isna()
    mv_roe_band = ((mv_pct >= 0.15) & (mv_pct <= 0.65)) | mv_pct.isna()

    # Soft non-neutral industry fundamental-momentum bonus (+20% additive rank weight)
    ind_soft_stock = pd.DataFrame(0.5, index=dates, columns=syms, dtype=float)
    # Group by the actual membership on each date, including for the industry cap.
    if "industry_l2" in daily:
        groups = daily.pivot(
            index="trade_date", columns="stock_code", values="industry_l2"
        ).reindex_like(close)
    elif industry_map:
        groups = pd.DataFrame(
            {c: industry_map.get(c, "Unknown") for c in syms}, index=dates
        )
    else:
        groups = None
    if groups is not None:
        index = pd.MultiIndex.from_product([dates, syms])
        membership = pd.Series(groups.to_numpy().ravel(), index=index)
        membership = membership.mask(membership.eq("Unknown"))
        keys = [index.get_level_values(0), membership]
        rev = pd.Series(q_sales_yoy.clip(-50.0, 200.0).to_numpy().ravel(), index=index)
        mom = pd.Series(ret_120_s10.to_numpy().ravel(), index=index)

        def industry_rank(series):
            means = series.groupby(keys).mean()
            return means.groupby(level=0).rank(pct=True)

        bonus = 0.5 * industry_rank(rev) + 0.5 * industry_rank(mom)
        aligned = (
            bonus.reindex(pd.MultiIndex.from_arrays(keys))
            .to_numpy()
            .reshape(close.shape)
        )
        ind_soft_stock = pd.DataFrame(aligned, index=dates, columns=syms).where(
            groups.notna() & groups.ne("Unknown"), 0.5
        )

    # Component 1: PS-to-Revenue-Acceleration Small-Mid
    ps_growth = q_sales_yoy.clip(0.0, 300.0) / np.log1p(ps_ttm.clip(0.2, 50.0))
    s_ps_rev = _cs_rank(
        (
            0.45 * _cs_rank(ps_growth)
            + 0.30 * _cs_rank(ret_60_s5)
            + 0.25 * _cs_rank(prox_120)
        ).where(
            mv_smallmid
            & (q_sales_yoy > 15.0)
            & (ps_ttm > 0.0)
            & crowd_ok
            & (ret_60_s5 > 0.0)
        )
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

    unclosed = _confirmed_gap(open_p, close, low_p)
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
    if groups is not None:
        by_ind = pd.Series(ret_60.to_numpy().ravel(), index=index).groupby(keys)
        many = by_ind.transform("size").ge(2)

        def broadcast(value):
            return pd.DataFrame(
                value.where(many).to_numpy().reshape(close.shape),
                index=dates,
                columns=syms,
            )

        ind_mom60_stock = broadcast(by_ind.transform("median"))
        ind_lead60_stock = broadcast(by_ind.transform("quantile", q=0.95))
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
    if "inv_rev_yoy" not in daily and "inventory" in daily.columns and "operating_revenue" in daily.columns:
        _inv = _opt_wide("inventory")
        _rev = _opt_wide("operating_revenue").where(lambda s: s > 0.0)
        _inv_r = _inv / _rev
        inv_rev_yoy = _inv_r - _inv_r.shift(252)
    if "ar_rev_yoy" not in daily and "accounts_receivable" in daily.columns and "operating_revenue" in daily.columns:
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
        & (inv_rev_yoy > 0.0)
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
        "spear7_gate": cat_gate,
        "spear7_catalyst": cat_sig,
        "spear8_score": spear8_score,
        "spear9_score": spear9_score,
        "spear3_score": spear3_score,
        "amt_20": amt_20,
        "s_ps_rev": s_ps_rev,
        "s_soft_ml": s_soft_ml,
        "s_mh_clean": s_mh_clean,
        "s_roe_lowturn": s_roe_lowturn,
    }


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
    # These periodic portfolios require a fresh selection at each review. The
    # builder creates new entry intents only. Existing lots expire in the account.
    fresh_review = strategy_id in {SPEAR1_ID, SPEAR4_ID, SPEAR5_ID, SPEAR6_ID, SPEAR7_ID}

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
        meta = pd.DataFrame()
        meta.attrs["data_diagnostics"] = {"missing_inputs": ["stock_daily"]}
        return pd.DataFrame(), meta

    diagnostics: dict[str, object] = {}
    datasets: list[str] = ["stock_daily"]
    if needs_fundamental:
        if "circ_mv" not in daily.columns and "circ_mv_cny" in daily.columns:
            daily["circ_mv"] = pd.to_numeric(daily["circ_mv_cny"], errors="coerce")
        diagnostics["daily_basic_rows"] = int(daily["circ_mv"].notna().sum()) if "circ_mv" in daily.columns else 0
        datasets.append("daily_basic")

    # Never apply a present-day classification to prior signal dates.
    ind_pit = provider.read(
        "industry_pit", DataRequest.build(end=win_end, stock_codes=codes)
    )
    daily = _industry_asof(daily, ind_pit)
    diagnostics["industry_pit_rows"] = int(len(ind_pit)) if ind_pit is not None else 0
    diagnostics["industry_missing_rows"] = int(daily.industry_l2.eq("Unknown").sum())
    datasets.append("industry_pit")
    if (
        score_key == "spear5_score"
        and "adj_close" not in daily
        and "pct_change" in daily
    ):
        from .factor_utils import attach_adjusted_close

        daily = attach_adjusted_close(daily)
        ratio = daily.adj_close / daily.close.replace(0.0, np.nan)
        for field in ("open", "high", "low"):
            daily["adj_" + field] = daily[field] * ratio

    # 3. Load PIT fina_indicator (extended 400d lookback so quarterly pub_date forward-fill is complete)
    if needs_fundamental:
        fina_start = (pd.Timestamp(win_start) - pd.Timedelta(days=400)).strftime(
            "%Y-%m-%d"
        )
        fina = _financial_history(
            provider,
            "fina_indicator",
            DataRequest.build(start=fina_start, end=win_end, stock_codes=codes),
        )
        daily, fina_diag = _merge_pit_fina_indicator(daily, fina)
        diagnostics.update(fina_diag)
        datasets.append("fina_indicator")

    # 3b. Load PIT financial_balance & financial_income (Spear-9 / Spear-10)
    if needs_balance_income:
        stmt_start = (pd.Timestamp(win_start) - pd.Timedelta(days=760)).strftime(
            "%Y-%m-%d"
        )
        stmt_req = DataRequest.build(start=stmt_start, end=win_end, stock_codes=codes)
        bal = _financial_history(provider, "financial_balance", stmt_req)
        inc = _financial_history(provider, "financial_income", stmt_req)
        daily, bal_diag = _merge_pit_balance_income(daily, bal, inc)
        diagnostics.update(bal_diag)
        datasets.extend(["financial_balance", "financial_income"])

    # 4. Load PIT repurchase announcements (Spear-4 and Spear-6)
    first_repurchase = pd.NaT
    if needs_repurchase:
        rep = provider.read("repurchase", req)
        diagnostics["repurchase_rows"] = int(len(rep)) if rep is not None else 0
        if rep is not None and not rep.empty:
            first_repurchase = pd.to_datetime(rep["trade_date"]).min()
            if "proc" in rep:
                # An explicitly cancelled announcement is not a new positive
                # catalyst. No plan ID exists to reverse any older announcement.
                cancelled = rep["proc"].astype(str).str.strip().isin({"撤回", "撤销", "终止", "停止"})
                diagnostics["repurchase_cancelled_rows"] = int(cancelled.sum())
                rep = rep.loc[~cancelled]
        daily = _attach_repurchase(daily, rep)
        diagnostics["repurchase_basis"] = "announcement_amount_not_plan_delta"
        datasets.append("repurchase")

    daily = apply_pool(daily, membership)
    daily = mark_tradable_flags(daily, provider)

    panels = compute_spear_factor_panels(daily)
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
        tmp["industry"] = tmp["industry_l2"]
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
    skipped_reviews: list[dict] = []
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

        if should_refresh or (not fresh_review and review_calendar is None and not active_weights):
            ts_key = pd.Timestamp(td)
            if fresh_review:
                # Never renew the previous batch when its event window expires or
                # the current inputs cannot support a new selection.
                active_weights, active_scores = {}, {}
                close_col = "adj_close" if "adj_close" in day_df else "close"
                required = {
                    "industry_pit": day_df.industry_l2.ne("Unknown"),
                    "stock_daily": pd.to_numeric(day_df[close_col], errors="coerce").gt(0),
                }
                if needs_fundamental:
                    required["daily_basic"] = day_df["circ_mv"].notna() if "circ_mv" in day_df else False
                    if strategy_id in {SPEAR1_ID, SPEAR4_ID}:
                        required["fina_indicator"] = day_df.q_sales_yoy.notna()
                    elif strategy_id == SPEAR7_ID:
                        required["fina_indicator"] = day_df.np_yoy.notna()
                    else:
                        required["fina_indicator"] = day_df.q_sales_source.notna()
                if needs_repurchase:
                    # No visible announcements is not proof of a completed window.
                    required["repurchase"] = pd.notna(first_repurchase) and first_repurchase <= ts_key
                valid = pd.DataFrame(required)
                day_df = day_df.loc[valid.all(axis=1)]
                if len(day_df) < MIN_NAMES and not valid.all().all():
                    skipped_reviews.append(dict(
                        trade_date=ts_key, review_status="missing_inputs",
                        missing_inputs="|".join(valid.columns[~valid.all()]),
                    ))
                    continue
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
                elif fresh_review:
                    skipped_reviews.append(dict(
                        trade_date=ts_key, review_status="no_eligible_selection", missing_inputs="",
                    ))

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
        if fresh_review and not meta.empty:
            meta = meta.assign(review_status="selected", missing_inputs="")
        if skipped_reviews:
            skipped = pd.DataFrame(skipped_reviews).assign(
                n_names=0, strategy_id=strategy_id, strategy_version=STRATEGY_VERSION,
                source_quality="external_unverified",
            )
            meta = pd.concat([meta, skipped], ignore_index=True).sort_values("trade_date").reset_index(drop=True)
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
