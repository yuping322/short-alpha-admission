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

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider

from .jq_complement_common import (
    apply_pool,
    emit_signals,
    load_price_panel,
    mark_tradable_flags,
    signal_window,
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
    close = wide_panel(daily, "adj_close")
    high = wide_panel(daily, "adj_high") if "adj_high" in daily.columns else close
    amt = wide_panel(daily, "amount") if "amount" in daily.columns else pd.DataFrame(MIN_AVG_AMOUNT_20D, index=close.index, columns=close.columns)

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

    # Strictly causal price-volume features
    ret_5 = close.pct_change(5)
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
    open_p = wide_panel(daily, "adj_open") if "adj_open" in daily.columns else close
    low_p = wide_panel(daily, "adj_low") if "adj_low" in daily.columns else close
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

    return {
        "spear1_score": spear1_score,
        "spear4_score": spear4_score,
        "spear5_score": spear5_score,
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
) -> tuple[pd.DataFrame, dict]:
    if provider is None:
        raise ValueError("provider is required for high_attack_spear strategy builder")

    win_start, win_end = signal_window(start, end, warmup_days=220)
    codes, membership = universe_codes(provider, pool, win_start, win_end)
    daily = load_price_panel(provider, codes, win_start, win_end)
    if daily.empty:
        return pd.DataFrame(), {"strategy_id": strategy_id, "rows": 0}

    # Merge optional daily_basic valuation columns (ps_ttm, circ_mv, turnover_rate_f_pct)
    try:
        basic = provider.get_data(
            DataRequest(dataset="daily_basic", symbols=codes, start_date=win_start, end_date=win_end)
        )
    except Exception:
        basic = pd.DataFrame()
    if basic is not None and not basic.empty:
        keep_cols = [c for c in ("trade_date", "stock_code", "ps_ttm", "circ_mv", "turnover_rate_f_pct") if c in basic.columns]
        if len(keep_cols) > 2:
            daily = daily.merge(basic[keep_cols].drop_duplicates(["trade_date", "stock_code"]), on=["trade_date", "stock_code"], how="left")

    # Load stock_basic industry mapping
    industry_map: dict[str, str] = {}
    try:
        sb = provider.get_data(DataRequest(dataset="stock_basic", symbols=codes))
        if sb is not None and not sb.empty and "industry" in sb.columns:
            industry_map = sb.drop_duplicates("stock_code").set_index("stock_code")["industry"].fillna("Unknown").to_dict()
    except Exception:
        pass

    daily = apply_pool(daily, membership)
    daily = mark_tradable_flags(daily)

    panels = compute_spear_factor_panels(daily, industry_map=industry_map)
    score_wide = panels[score_key]
    amt_20_wide = panels["amt_20"]

    trade_dates = sorted(daily["trade_date"].unique())
    eval_dates = [d for d in trade_dates if str(d)[:10] >= str(start)[:10] and (end is None or str(d)[:10] <= str(end)[:10])]

    chosen_frames: list[pd.DataFrame] = []
    active_roster: list[str] = []
    active_scores: dict[str, float] = {}

    for idx_d, td in enumerate(eval_dates):
        should_refresh = (idx_d % max(1, int(hold_days)) == 0)
        day_df = daily.loc[daily["trade_date"] == td].copy()
        if day_df.empty:
            continue

        if should_refresh or not active_roster:
            ts_key = pd.Timestamp(td)
            if ts_key in score_wide.index:
                s_row = score_wide.loc[ts_key]
                a_row = amt_20_wide.loc[ts_key]
                day_df["score"] = day_df["stock_code"].map(s_row)
                day_df["amt_20"] = day_df["stock_code"].map(a_row)
                day_df["industry"] = day_df["stock_code"].map(industry_map).fillna("Unknown")

                trad_col = "is_tradable" if "is_tradable" in day_df.columns else None
                cand = day_df[day_df["score"].notna() & (day_df["amt_20"] >= float(min_avg_amount_20d))].copy()
                if trad_col:
                    cand = cand[cand[trad_col].astype(bool)]

                if len(cand) >= MIN_NAMES:
                    chosen_codes, chosen_scores = select_buffered_with_industry_cap(
                        cand,
                        prev_holdings=[],
                        top_n=top_n,
                        exit_rank=top_n,
                        max_industry_weight=max_industry_weight,
                    )
                    if chosen_codes:
                        active_roster = list(chosen_codes)
                        active_scores = dict(chosen_scores)

        if not active_roster or (not emit_daily and not should_refresh):
            continue

        day_sel = day_df.loc[day_df["stock_code"].isin(active_roster)].drop_duplicates("stock_code").copy()
        if day_sel.empty:
            continue
        day_sel["score"] = day_sel["stock_code"].map(active_scores).fillna(0.0).astype(float)
        day_sel["raw_weight"] = 1.0 / float(len(day_sel))
        chosen_frames.append(day_sel)

    selected = pd.concat(chosen_frames, ignore_index=True) if chosen_frames else pd.DataFrame()
    datasets = ["stock_daily", "daily_basic", "stock_basic"]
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
        signals["tranche_divisor"] = int(hold_days) if emit_daily else 1
    return signals, meta


def build_spear_ps_mainline_attack(
    root: Path,
    *,
    start: str,
    end: str | None = None,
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
        provider=provider,
        **kwargs,
    )


def build_spear_dualcore_allattack(
    root: Path,
    *,
    start: str,
    end: str | None = None,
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
        provider=provider,
        **kwargs,
    )


def build_spear_repurchase_mom(
    root: Path,
    *,
    start: str,
    end: str | None = None,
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
        provider=provider,
        **kwargs,
    )


def build_spear_unclosed_gap(
    root: Path,
    *,
    start: str,
    end: str | None = None,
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
        provider=provider,
        **kwargs,
    )


SPECS = (
    (SPEAR1_ID, build_spear_ps_mainline_attack, FAMILY),
    (SPEAR3_ID, build_spear_dualcore_allattack, FAMILY),
    (SPEAR4_ID, build_spear_repurchase_mom, FAMILY),
    (SPEAR5_ID, build_spear_unclosed_gap, FAMILY),
)
