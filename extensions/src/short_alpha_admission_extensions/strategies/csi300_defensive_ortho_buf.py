"""Track A: Slow-Horizon Defensive Structure + Cashflow Orthogonal Multi-Factor Strategy.

SAA Strategy ID: ``csi300_defensive_ortho_buf_v1`` (works across CSI300 / CSI500 / ZZ800 / CSI1000).

Four low-turnover orthogonal slow-horizon pillars (all strictly causal):
1. ``-liquidity_liq_beta_120``: Low 120d free-float liquidity beta vs. market volume growth.
2. ``-skewness_120``: Low 120d daily return skewness (avoids right-tail lottery drag).
3. ``-jump_risk_overnight_20``: Low 20d overnight jump intensity (std of |ln(open/prev_close)|).
4. ``cashflow_quality_pit``: Strictly PIT operating cashflow yield (``operating_cf / circ_mv``
   gated by ``pub_date < trade_date``; falls back to ``dv_ttm`` when quarterly cashflow is absent).

Optional Component C fast-cycle entry overlay (``alpha191_059`` + ``-WVMA20``) re-ranks
only new candidate entries inside Top ``2*top_n`` without increasing incumbent churn.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.market_data.provider import MarketDataProvider

from .jq_complement_common import (
    apply_pool,
    emit_signals,
    load_price_panel,
    mark_tradable_flags,
    rebalance_dates,
    signal_window,
    universe_codes,
)
from .ortho_multifactor_common import (
    combine_cross_section,
    neutralize_cross_section,
    select_buffered_with_industry_cap,
    wide_panel,
)

STRATEGY_ID = "csi300_defensive_ortho_buf_v1"
STRATEGY_VERSION = "v1"
FAMILY = "csi300_defensive_ortho"
HOLD_DAYS = 20
TOP_N = 20
EXIT_RANK = 50
MIN_NAMES = 5


def compute_fast_overlay_panel(
    close: pd.DataFrame,
    high: pd.DataFrame,
    low: pd.DataFrame,
    volume: pd.DataFrame,
) -> pd.DataFrame:
    """Component C: Strictly causal fast-cycle entry overlay (alpha191_059 - WVMA20)."""
    prev_close = close.shift(1)
    # alpha191_059: sum(close == prev_close ? 0 : close - (close > prev_close ? min(low, prev_close) : max(high, prev_close)), 20)
    low_ref = np.minimum(low, prev_close)
    high_ref = np.maximum(high, prev_close)
    diff = np.where(
        close > prev_close,
        close - low_ref,
        np.where(close < prev_close, close - high_ref, 0.0),
    )
    a191_059 = pd.DataFrame(diff, index=close.index, columns=close.columns).rolling(20, min_periods=10).sum()

    # -qlib_alpha158_WVMA20: -std(|ret| * vol, 20) / (mean(|ret| * vol, 20) + eps)
    abs_ret_vol = close.pct_change(fill_method=None).abs() * volume
    wvma20 = abs_ret_vol.rolling(20, min_periods=10).std() / (
        abs_ret_vol.rolling(20, min_periods=10).mean().replace(0.0, np.nan) + 1e-12
    )
    neg_wvma20 = -wvma20.replace([np.inf, -np.inf], np.nan)

    # Blend cross-sectional ranks per day
    r1 = a191_059.rank(axis=1, pct=True)
    r2 = neg_wvma20.rank(axis=1, pct=True)
    return 0.5 * r1 + 0.5 * r2


def compute_track_a_factor_panels(
    panel: pd.DataFrame,
    *,
    cashflow_pit: pd.DataFrame | None = None,
) -> tuple[dict[str, pd.DataFrame], pd.DataFrame, pd.DataFrame]:
    """Compute strictly causal Track A slow defensive factor panels + vol_20 + fast overlay."""
    close = wide_panel(panel, "close")
    open_p = wide_panel(panel, "open")
    high = wide_panel(panel, "high")
    low = wide_panel(panel, "low")
    volume = wide_panel(panel, "volume")

    if "adj_factor" in panel.columns and panel["adj_factor"].notna().any():
        adj = wide_panel(panel, "adj_factor").reindex_like(close)
        px_ret = close * adj.where(adj.notna() & (adj > 0), 1.0)
    else:
        px_ret = close

    ret_1d = px_ret.replace(0, np.nan).pct_change(fill_method=None)
    vol_20 = ret_1d.rolling(20, min_periods=10).std()

    # Pillar 1: -liquidity_liq_beta_120 (prefers PIT free-float turnover_rate_f_pct)
    market_vol = volume.sum(axis=1, min_count=1).replace(0, np.nan)
    market_vol_pct = market_vol.pct_change(fill_method=None)
    if "turnover_rate_f_pct" in panel.columns and panel["turnover_rate_f_pct"].notna().any():
        liq_base = wide_panel(panel, "turnover_rate_f_pct").reindex_like(volume)
        liq_base = liq_base.where(liq_base.notna() & (liq_base > 0), volume)
    else:
        liq_base = volume
    liq_chg = liq_base.replace(0, np.nan).pct_change(fill_method=None)
    cov_liq = liq_chg.rolling(120, min_periods=30).cov(market_vol_pct)
    var_mkt = market_vol_pct.rolling(120, min_periods=30).var()
    p1_neg_liq_beta = -(cov_liq.div(var_mkt.replace(0, np.nan), axis=0).replace([np.inf, -np.inf], np.nan))

    # Pillar 2: -skewness_120
    p2_neg_skew = -ret_1d.rolling(120, min_periods=40).skew()

    # Pillar 3: -jump_risk_overnight_20 (exact analysis_v2/factors/volatility_extended.py:
    # 20d fraction of days where |ln(open / prev_close)| > 3 * rolling_20d_ret_std)
    prev_close = close.shift(1).replace(0, np.nan)
    overnight_gap = np.log((open_p / prev_close).where((open_p > 0) & (prev_close > 0)).clip(lower=1e-10))
    is_jump = (overnight_gap.abs() > 3.0 * vol_20).astype(float)
    p3_neg_jump = -is_jump.rolling(20, min_periods=10).mean()

    # Pillar 4: Strictly PIT Cashflow Quality (operating_cf / circ_mv, fallback dv_ttm)
    p4_cf = pd.DataFrame(np.nan, index=close.index, columns=close.columns, dtype=float)
    if cashflow_pit is not None and not cashflow_pit.empty and "circ_mv_cny" in panel.columns:
        circ_mv = wide_panel(panel, "circ_mv_cny").reindex_like(close).replace(0, np.nan)
        cf = cashflow_pit.copy()
        cf = cf.dropna(subset=["stock_code", "pub_date", "operating_cf"])
        cf["pub_date"] = pd.to_datetime(cf["pub_date"]) if pd.api.types.is_datetime64_any_dtype(close.index) else pd.to_datetime(cf["pub_date"]).dt.strftime("%Y-%m-%d")
        cf = cf.sort_values(["stock_code", "pub_date", "report_date"]).drop_duplicates(
            subset=["stock_code", "pub_date"], keep="last"
        )
        # Pivot by pub_date and strictly forward-fill onto trade_dates (known at pub_date <= T)
        cf_wide = cf.pivot(index="pub_date", columns="stock_code", values="operating_cf")
        all_dates = sorted(set(close.index.astype(str)) | set(cf_wide.index.astype(str)))
        cf_aligned = cf_wide.reindex(index=all_dates, columns=close.columns).ffill().reindex(index=close.index.astype(str))
        cf_aligned.index = close.index
        p4_cf = (cf_aligned / circ_mv).replace([np.inf, -np.inf], np.nan)

    if p4_cf.notna().sum().sum() < 50 and "dv_ttm" in panel.columns and panel["dv_ttm"].notna().any():
        p4_cf = wide_panel(panel, "dv_ttm").reindex_like(close)
    elif p4_cf.notna().sum().sum() < 50 and "pb" in panel.columns and panel["pb"].notna().any():
        pb_w = wide_panel(panel, "pb").reindex_like(close)
        p4_cf = -(pb_w.where(pb_w > 0))

    fast_overlay = compute_fast_overlay_panel(close, high, low, volume)

    return (
        {
            "neg_liq_beta_120": p1_neg_liq_beta,
            "neg_skewness_120": p2_neg_skew,
            "neg_jump_overnight_20": p3_neg_jump,
            "cashflow_quality_pit": p4_cf,
        },
        vol_20,
        fast_overlay,
    )


def build_csi300_defensive_ortho_buf(
    root: Path,
    start: str,
    end: str | None = None,
    *,
    data_provider: MarketDataProvider,
    top_n: int = TOP_N,
    exit_rank: int = EXIT_RANK,
    hold_days: int = HOLD_DAYS,
    min_names: int = MIN_NAMES,
    pool: str = "csi300",
    rebalance: str = "monthly",
    neut_mode: str = "dual",
    combine_method: str = "equal",
    weight_scheme: str = "inv_vol",
    max_industry_weight: float = 0.20,
    max_single_weight: float = 0.08,
    use_fast_overlay: bool = False,
    emit_daily: bool = True,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build SAA-compliant signals and observations for Track A (``csi300_defensive_ortho_buf_v1``)."""
    del root, kwargs
    codes, history = universe_codes(data_provider, pool, start, end)
    panel, request = load_price_panel(
        data_provider,
        start,
        end,
        stock_codes=codes or None,
        lookback_days=260,
        require_basics=False,
    )
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    if pool:
        panel = apply_pool(panel, history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Optional enrichment: daily_basic (turnover_rate_f_pct, circ_mv_cny, pb, dv_ttm) & industry & PIT cashflow
    try:
        db = data_provider.read("daily_basic", request)
        if isinstance(db, pd.DataFrame) and not db.empty:
            keep = [c for c in ["stock_code", "trade_date", "turnover_rate_f_pct", "circ_mv_cny", "pb", "dv_ttm"] if c in db.columns]
            db_sub = db[keep].copy()
            if pd.api.types.is_datetime64_any_dtype(panel["trade_date"]):
                db_sub["trade_date"] = pd.to_datetime(db_sub["trade_date"])
            else:
                db_sub["trade_date"] = db_sub["trade_date"].astype(str)
            db_sub = db_sub.drop_duplicates(["stock_code", "trade_date"], keep="last")
            new_cols = [c for c in keep if c not in panel.columns or c in {"stock_code", "trade_date"}]
            if len(new_cols) > 2:
                panel = panel.merge(db_sub[new_cols], on=["stock_code", "trade_date"], how="left")
    except Exception:
        pass

    ind_map: pd.Series | None = None
    try:
        ind_df = data_provider.read("industry", None)
        if isinstance(ind_df, pd.DataFrame) and not ind_df.empty and "stock_code" in ind_df.columns:
            col = next((c for c in ["industry_l1", "industry", "l1_name"] if c in ind_df.columns), None)
            if col:
                ind_map = ind_df.drop_duplicates("stock_code").set_index("stock_code")[col]
    except Exception:
        pass

    cashflow_pit: pd.DataFrame | None = None
    try:
        cf_df = data_provider.read("financial_cashflow", None)
        if isinstance(cf_df, pd.DataFrame) and not cf_df.empty:
            cashflow_pit = cf_df
    except Exception:
        pass

    active_mask = (
        (pd.to_numeric(panel["close"], errors="coerce") > 0)
        & (pd.to_numeric(panel["volume"], errors="coerce") > 0)
        & (pd.to_numeric(panel["amount_cny"], errors="coerce") > 0)
    )
    panel = panel.loc[active_mask].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    panel = mark_tradable_flags(panel, data_provider)
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)

    factor_panels, vol_20, fast_overlay = compute_track_a_factor_panels(panel, cashflow_pit=cashflow_pit)
    log_mv_wide = np.log(wide_panel(panel, "circ_mv_cny").where(lambda x: x > 0)) if "circ_mv_cny" in panel.columns else pd.DataFrame()

    window = signal_window(panel, start)
    if window.empty:
        return pd.DataFrame(), pd.DataFrame()

    tradable_win = window.loc[~window["is_st"].fillna(False)].copy()
    day_counts = tradable_win.groupby("trade_date")["stock_code"].nunique()
    valid_days = sorted(day_counts.loc[day_counts >= min_names].index.tolist())
    if not valid_days:
        return pd.DataFrame(), pd.DataFrame()

    valid_day_series = pd.Series(valid_days)
    rebal_mask = rebalance_dates(valid_day_series, rebalance)
    rebal_set = set(valid_day_series.loc[rebal_mask.to_numpy()].tolist())

    held: set[str] = set()
    active_roster: list[str] = []
    active_scores: pd.Series = pd.Series(dtype=float)
    active_weights: pd.Series = pd.Series(dtype=float)
    chosen_frames: list[pd.DataFrame] = []
    by_day = {d: grp for d, grp in tradable_win.groupby("trade_date", sort=True)}

    for day in valid_days:
        day_df = by_day.get(day)
        if day_df is None or len(day_df) < min_names:
            continue

        should_refresh = (day in rebal_set) or (not active_roster)
        if should_refresh:
            day_codes = day_df["stock_code"].drop_duplicates().tolist()
            day_ind = ind_map.reindex(day_codes) if ind_map is not None else None
            day_lmv = log_mv_wide.loc[day].reindex(day_codes) if (not log_mv_wide.empty and day in log_mv_wide.index) else None
            day_vol = vol_20.loc[day].reindex(day_codes) if day in vol_20.index else None
            day_ov = fast_overlay.loc[day].reindex(day_codes) if (use_fast_overlay and day in fast_overlay.index) else None

            norm_cols: list[pd.Series] = []
            for fname, fpanel in factor_panels.items():
                if day not in fpanel.index:
                    continue
                raw_s = fpanel.loc[day].reindex(day_codes)
                if int(raw_s.notna().sum()) < min_names:
                    continue
                norm_s = neutralize_cross_section(raw_s, industry=day_ind, log_mv=day_lmv, mode=neut_mode)
                if int(norm_s.notna().sum()) >= min_names:
                    norm_cols.append(norm_s.rename(fname))

            if len(norm_cols) >= 2:
                comp = combine_cross_section(
                    pd.concat(norm_cols, axis=1),
                    method=combine_method,
                    min_pillars=min(3, len(norm_cols)),
                )
                chosen_codes, chosen_scores, chosen_w = select_buffered_with_industry_cap(
                    comp,
                    held,
                    industry=day_ind,
                    vol_20=day_vol,
                    overlay_scores=day_ov,
                    top_n=top_n,
                    exit_rank=exit_rank,
                    min_names=min_names,
                    max_industry_weight=max_industry_weight,
                    max_single_weight=max_single_weight,
                    weight_scheme=weight_scheme,
                )
                if chosen_codes:
                    held = set(chosen_codes)
                    active_roster = chosen_codes
                    active_scores = chosen_scores
                    active_weights = chosen_w

        if not active_roster:
            continue
        if not emit_daily and not should_refresh:
            continue

        day_sel = (
            day_df.loc[day_df["stock_code"].isin(active_roster)]
            .drop_duplicates("stock_code")
            .copy()
        )
        if day_sel.empty:
            continue
        day_sel["signal_score"] = day_sel["stock_code"].map(active_scores).fillna(0.0).astype(float)
        w_mapped = day_sel["stock_code"].map(active_weights).fillna(0.0).astype(float)
        w_sum = float(w_mapped.sum())
        day_sel["raw_weight"] = (w_mapped / w_sum) if w_sum > 0 else (1.0 / float(len(day_sel)))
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
        beta_tag=pool,
        alpha_tag="defensive_ortho_liqbeta_skew_jump_cf",
        provider=data_provider,
        datasets=["stock_daily", "daily_basic", "universe_csi300_pit", "stock_basic"],
    )
    if not signals.empty and "raw_weight" in selected.columns and weight_scheme != "equal":
        w_df = selected[["trade_date", "stock_code", "raw_weight"]].copy()
        w_df["signal_date"] = pd.to_datetime(w_df["trade_date"]).dt.strftime("%Y-%m-%d")
        sig_key = pd.to_datetime(signals["signal_date"]).dt.strftime("%Y-%m-%d")
        w_map = w_df.set_index(["signal_date", "stock_code"])["raw_weight"]
        mapped = pd.Series(
            [w_map.get((d, s), np.nan) for d, s in zip(sig_key, signals["stock_code"])],
            index=signals.index,
            dtype=float,
        )
        valid_m = mapped.notna() & (mapped > 0)
        if valid_m.any():
            signals.loc[valid_m, "target_weight"] = mapped.loc[valid_m]
            denom = signals.groupby("signal_date")["target_weight"].transform("sum").replace(0.0, np.nan)
            signals["target_weight"] = (signals["target_weight"] / denom).fillna(signals["target_weight"])
    return signals, meta
