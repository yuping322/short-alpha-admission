"""Track B: Mid-Horizon Volume-Price Stability + Valuation Structure Multi-Factor Strategy.

SAA Strategy ID: ``csi500_pv_val_ortho_buf_v1`` (default pool CSI500; cross-pool ready for
CSI300 / ZZ800 / CSI1000).

Five orthogonal mid-horizon pillars (10-15d biweekly cadence, all strictly causal):
1. ``prod_amt_std``: ``-ts_std(amount_cny, 10)`` (quiet institutional flow).
2. ``talib_CORREL_20``: ``rolling_corr(high, low, 20)`` (coherent intraday range structure).
3. ``-idiosyncratic_skewness_60``: Negative 60d skewness of market-residual returns.
4. ``val_pb_amt_corr``: Low PB blended with negative 20d PB-amount correlation.
5. ``prod_pv_anomaly_std``: ``-ts_std(close/open - 1, 20)`` (intraday return stability).

Refreshes on deterministic biweekly calendar checkpoints (1st & 16th transitions,
~10 trading days apart, ``hold_days=10``) with Top-25 / Exit-60 causal rank buffer,
SW-L1 ``<=20%`` industry cap, and daily roster emission for full SAA tranche usage.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.market_data.provider import MarketDataProvider

from .csi300_defensive_ortho_buf import compute_fast_overlay_panel
from .jq_complement_common import (
    apply_pool,
    emit_signals,
    load_price_panel,
    mark_tradable_flags,
    signal_window,
    universe_codes,
)
from .ortho_multifactor_common import (
    combine_cross_section,
    neutralize_cross_section,
    select_buffered_with_industry_cap,
    wide_panel,
)

STRATEGY_ID = "csi500_pv_val_ortho_buf_v1"
STRATEGY_VERSION = "v1"
FAMILY = "csi500_pv_val_ortho"
HOLD_DAYS = 10
TOP_N = 25
EXIT_RANK = 60
MIN_NAMES = 5


def _biweekly_checkpoints(valid_days: list[str]) -> set[str]:
    """Deterministic 1st and 16th calendar-day transitions (~10 trading days apart)."""
    rebal: set[str] = set()
    prev_bucket: tuple[int, int, int] | None = None
    for d in valid_days:
        ts = pd.Timestamp(d)
        bucket = (ts.year, ts.month, 0 if ts.day < 16 else 1)
        if bucket != prev_bucket:
            rebal.add(d)
            prev_bucket = bucket
    return rebal


def compute_track_b_factor_panels(
    panel: pd.DataFrame,
    *,
    ema_span: int = 3,
) -> tuple[dict[str, pd.DataFrame], pd.DataFrame, pd.DataFrame]:
    """Compute strictly causal Track B mid-horizon factor panels + vol_20 + fast overlay."""
    open_p = wide_panel(panel, "open")
    high = wide_panel(panel, "high")
    low = wide_panel(panel, "low")
    close = wide_panel(panel, "close")
    volume = wide_panel(panel, "volume")
    amount = wide_panel(panel, "amount_cny")

    if "adj_factor" in panel.columns and panel["adj_factor"].notna().any():
        adj = wide_panel(panel, "adj_factor").reindex_like(close)
        px_ret = close * adj.where(adj.notna() & (adj > 0), 1.0)
    else:
        px_ret = close

    ret_1d = px_ret.replace(0, np.nan).pct_change(fill_method=None)
    vol_20 = ret_1d.rolling(20, min_periods=10).std()

    def _smooth(df: pd.DataFrame) -> pd.DataFrame:
        if ema_span and ema_span > 1:
            return df.ewm(span=ema_span, min_periods=1).mean()
        return df

    # Pillar 1: prod_amt_std = -ts_std(amount_cny, 10)
    p1_amt_std = _smooth(-amount.rolling(10, min_periods=10).std())

    # Pillar 2: talib_CORREL_20 = rolling_corr(high, low, 20)
    p2_correl = _smooth(
        high.rolling(20, min_periods=15).corr(low).replace([np.inf, -np.inf], np.nan)
    )

    # Pillar 3: -idiosyncratic_skewness_60 (skewness of 60d market-residual returns)
    mkt_ret = ret_1d.mean(axis=1)
    cov_m = ret_1d.rolling(60, min_periods=25).cov(mkt_ret)
    var_m = mkt_ret.rolling(60, min_periods=25).var().replace(0.0, np.nan)
    beta_60 = cov_m.div(var_m, axis=0).replace([np.inf, -np.inf], np.nan)
    idio_ret = ret_1d - beta_60.mul(mkt_ret, axis=0)
    p3_neg_idio_skew = -idio_ret.rolling(60, min_periods=30).skew()

    # Pillar 4: val_pb_amt_corr (low PB + negative 20d corr(PB, amount))
    if "pb" in panel.columns and panel["pb"].notna().any():
        pb_w = wide_panel(panel, "pb").reindex_like(close)
        pb_pos = pb_w.where(pb_w > 0)
        pb_amt_corr = pb_pos.rolling(20, min_periods=15).corr(amount).replace([np.inf, -np.inf], np.nan)
        # Blend cross-sectional rank of (-pb) and (-pb_amt_corr)
        r_pb = (-pb_pos).rank(axis=1, pct=True)
        r_corr = (-pb_amt_corr).rank(axis=1, pct=True)
        p4_val_pb_amt = _smooth(0.5 * r_pb + 0.5 * r_corr)
    else:
        pv_corr = close.rolling(20, min_periods=15).corr(amount).replace([np.inf, -np.inf], np.nan)
        p4_val_pb_amt = _smooth(-pv_corr)

    # Pillar 5: prod_pv_anomaly_std = -ts_std(close/open - 1, 20)
    intraday_ret = (close / open_p.replace(0.0, np.nan) - 1.0).replace([np.inf, -np.inf], np.nan)
    p5_intraday_std = _smooth(-intraday_ret.rolling(20, min_periods=12).std())

    fast_overlay = compute_fast_overlay_panel(close, high, low, volume)

    return (
        {
            "prod_amt_std": p1_amt_std,
            "talib_correl_20": p2_correl,
            "neg_idio_skew_60": p3_neg_idio_skew,
            "val_pb_amt_corr": p4_val_pb_amt,
            "prod_pv_anomaly_std": p5_intraday_std,
        },
        vol_20,
        fast_overlay,
    )


def build_csi500_pv_val_ortho_buf(
    root: Path,
    start: str,
    end: str | None = None,
    *,
    data_provider: MarketDataProvider,
    top_n: int = TOP_N,
    exit_rank: int = EXIT_RANK,
    hold_days: int = HOLD_DAYS,
    min_names: int = MIN_NAMES,
    pool: str = "csi500",
    neut_mode: str = "dual",
    combine_method: str = "corr_penalized",
    weight_scheme: str = "equal",
    max_industry_weight: float = 0.20,
    max_single_weight: float = 0.06,
    ema_span: int = 3,
    use_fast_overlay: bool = False,
    emit_daily: bool = True,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build SAA-compliant signals and observations for Track B (``csi500_pv_val_ortho_buf_v1``)."""
    del root, kwargs
    codes, history = universe_codes(data_provider, pool, start, end)
    panel, request = load_price_panel(
        data_provider,
        start,
        end,
        stock_codes=codes or None,
        lookback_days=160,
        require_basics=False,
    )
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    if pool:
        panel = apply_pool(panel, history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    try:
        db = data_provider.read("daily_basic", request)
        if isinstance(db, pd.DataFrame) and not db.empty:
            keep = [c for c in ["stock_code", "trade_date", "turnover_rate_f_pct", "circ_mv_cny", "pb"] if c in db.columns]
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

    factor_panels, vol_20, fast_overlay = compute_track_b_factor_panels(panel, ema_span=ema_span)
    log_mv_wide = np.log(wide_panel(panel, "circ_mv_cny").where(lambda x: x > 0)) if "circ_mv_cny" in panel.columns else pd.DataFrame()

    window = signal_window(panel, start)
    if window.empty:
        return pd.DataFrame(), pd.DataFrame()

    tradable_win = window.loc[~window["is_st"].fillna(False)].copy()
    day_counts = tradable_win.groupby("trade_date")["stock_code"].nunique()
    valid_days = sorted(day_counts.loc[day_counts >= min_names].index.tolist())
    if not valid_days:
        return pd.DataFrame(), pd.DataFrame()

    rebal_set = _biweekly_checkpoints(valid_days)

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

            if len(norm_cols) >= 3:
                comp = combine_cross_section(
                    pd.concat(norm_cols, axis=1),
                    method=combine_method,
                    min_pillars=3,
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
        alpha_tag="midfreq_pv_val_amtstd_correl_idioskew_pbamt",
        provider=data_provider,
        datasets=["stock_daily", "daily_basic", "universe_csi500_pit", "stock_basic"],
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
