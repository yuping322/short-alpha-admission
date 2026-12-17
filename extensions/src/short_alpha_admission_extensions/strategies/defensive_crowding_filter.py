"""Plug-and-play SAA Defensive Crowding & Lottery Risk Filter.

Grounded in the 2018-2026 (9-year) true-PIT Tushare Pro audit:
  * Standalone long-only portfolios built purely from defensive factors
    (`-liq_beta_120`, `-skewness_120`, `-jump_risk_overnight_20`, PIT cashflow/dv)
    deliver strong crisis armor (2018 bear, 2021 core crash, 2024 Q1 liquidity
    shock) and cut max drawdown from ~-45% to ~-24%, but lag momentum bull runs.
  * Repurposing those exact factors as a **negative exclusion overlay** lets
    existing higher-Sharpe SAA equity engines exclude the top-decile / top-20%
    most crowded, high-liquidity-beta, lottery-skew stocks on each signal date
    while keeping their core alpha engine intact.

All signals are strictly causal (using data <= signal_date) and re-normalize
remaining ``target_weight`` per ``signal_date`` to sum to 1.0.
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from .ortho_multifactor_common import wide_panel


def compute_crowding_risk_panel(
    panel: pd.DataFrame,
    *,
    cashflow_pit: pd.DataFrame | None = None,
    use_dv_floor: bool = False,
    liq_window: int = 120,
    skew_window: int = 120,
    jump_window: int = 20,
) -> pd.DataFrame:
    """Return wide DataFrame (index=trade_date, columns=stock_code) of cross-sectional
    crowding/lottery risk percentiles in ``[0, 1]`` (higher = riskier / more crowded).

    Strictly causal: every date T uses only market/fundamental data available on or
    before T (``pub_date <= T`` for quarterly cashflow).
    """
    if panel.empty:
        return pd.DataFrame()

    close = wide_panel(panel, "close")
    open_p = wide_panel(panel, "open").reindex_like(close)
    if "adj_factor" in panel.columns:
        adj = wide_panel(panel, "adj_factor").reindex_like(close)
        px_ret = close * adj.where(adj.notna() & (adj > 0), 1.0)
    else:
        px_ret = close

    ret_1d = px_ret.replace(0, np.nan).pct_change(fill_method=None)
    vol_20 = ret_1d.rolling(jump_window, min_periods=10).std()

    # 1. +liquidity_liq_beta_120 (real PIT turnover_rate_f_pct preferred, volume fallback)
    if "turnover_rate_f_pct" in panel.columns:
        tr = wide_panel(panel, "turnover_rate_f_pct").reindex_like(close)
        if tr.notna().sum().sum() < 100:
            tr = wide_panel(panel, "volume").reindex_like(close)
    else:
        tr = wide_panel(panel, "volume").reindex_like(close)

    d_tr = tr.diff()
    mkt_d_tr = d_tr.mean(axis=1)
    cov_tr = d_tr.rolling(liq_window, min_periods=40).cov(mkt_d_tr)
    var_tr = mkt_d_tr.rolling(liq_window, min_periods=40).var().replace(0.0, np.nan)
    risk_liq_beta = cov_tr.div(var_tr, axis=0)

    # 2. +skewness_120 (high right-tail lottery skewness = higher crash/drag risk)
    risk_skew = ret_1d.rolling(skew_window, min_periods=40).skew()

    # 3. +jump_risk_overnight_20 (exact analysis_v2 3-sigma overnight jump frequency)
    prev_close = close.shift(1).replace(0, np.nan)
    overnight_gap = np.log((open_p / prev_close).where((open_p > 0) & (prev_close > 0)).clip(lower=1e-10))
    is_jump = (overnight_gap.abs() > 3.0 * vol_20).astype(float)
    risk_jump = is_jump.rolling(jump_window, min_periods=10).mean()

    pillars: list[pd.DataFrame] = [
        risk_liq_beta.rank(axis=1, pct=True),
        risk_skew.rank(axis=1, pct=True),
        risk_jump.rank(axis=1, pct=True),
    ]

    # 4. Optional cashflow / dividend safety damper (higher risk when CF/dv is weak)
    if cashflow_pit is not None and not cashflow_pit.empty and "circ_mv_cny" in panel.columns:
        circ_mv = wide_panel(panel, "circ_mv_cny").reindex_like(close).replace(0, np.nan)
        cf = cashflow_pit.dropna(subset=["stock_code", "pub_date", "operating_cf"]).copy()
        cf["pub_date"] = (
            pd.to_datetime(cf["pub_date"])
            if pd.api.types.is_datetime64_any_dtype(close.index)
            else pd.to_datetime(cf["pub_date"]).dt.strftime("%Y-%m-%d")
        )
        cf = cf.sort_values(["stock_code", "pub_date"]).drop_duplicates(["stock_code", "pub_date"], keep="last")
        cf_piv = cf.pivot_table(index="pub_date", columns="stock_code", values="operating_cf", aggfunc="last")
        all_dates = close.index.union(cf_piv.index).sort_values()
        cf_ffill = cf_piv.reindex(all_dates).ffill().reindex(index=close.index, columns=close.columns)
        cf_yield = cf_ffill / circ_mv
        if cf_yield.notna().sum().sum() >= 100:
            pillars.append((-cf_yield).rank(axis=1, pct=True))
    elif use_dv_floor and "dv_ttm" in panel.columns:
        dv = wide_panel(panel, "dv_ttm").reindex_like(close)
        if dv.notna().sum().sum() >= 100:
            pillars.append((-dv).rank(axis=1, pct=True))

    # Equal-weight mean of available risk percentiles, then cross-sectional percentile [0, 1]
    stack = np.stack([p.to_numpy(dtype=float) for p in pillars], axis=0)
    with np.errstate(all="ignore"):
        mean_risk = np.nanmean(stack, axis=0)
    composite = pd.DataFrame(mean_risk, index=close.index, columns=close.columns)
    return composite.rank(axis=1, pct=True)


def apply_defensive_crowding_filter(
    signals: pd.DataFrame,
    panel: pd.DataFrame,
    *,
    drop_top_pct: float = 0.20,
    min_keep: int = 5,
    cashflow_pit: pd.DataFrame | None = None,
    use_dv_floor: bool = False,
    risk_panel: pd.DataFrame | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Filter out high-crowding / high-lottery-risk names from any SAA signal table.

    Parameters
    ----------
    signals : pd.DataFrame
        Standard SAA signal DataFrame containing at least ``signal_date``,
        ``stock_code``, and ``target_weight``.
    panel : pd.DataFrame
        Price/daily_basic panel covering the signal window + 120d lookback.
    drop_top_pct : float, default 0.20
        Cross-sectional top risk fraction to exclude (0.20 = exclude stocks in
        the top 20% crowding/lottery risk on ``signal_date``).
    min_keep : int, default 5
        Minimum number of names to retain on any ``signal_date`` (if filtering
        would leave fewer than ``min_keep``, retains the ``min_keep`` lowest-risk
        names from that day's signal roster).
    """
    if signals.empty or drop_top_pct <= 0.0:
        return signals.copy(), {"enabled": False, "rows_before": int(len(signals)), "rows_after": int(len(signals)), "excluded_pct": 0.0}

    rp = risk_panel if risk_panel is not None else compute_crowding_risk_panel(
        panel, cashflow_pit=cashflow_pit, use_dv_floor=use_dv_floor
    )
    if rp.empty:
        return signals.copy(), {"enabled": False, "rows_before": int(len(signals)), "rows_after": int(len(signals)), "excluded_pct": 0.0}

    # Normalize index to YYYY-MM-DD strings for exact matching
    rp_idx_str = pd.to_datetime(rp.index).strftime("%Y-%m-%d")
    rp_str = rp.copy()
    rp_str.index = rp_idx_str
    rp_str = rp_str[~rp_str.index.duplicated(keep="last")]

    threshold = 1.0 - float(drop_top_pct)
    sig = signals.copy()
    sig["_sig_dt"] = pd.to_datetime(sig["signal_date"]).dt.strftime("%Y-%m-%d")

    kept_chunks: list[pd.DataFrame] = []
    for dt, grp in sig.groupby("_sig_dt", sort=True):
        if dt not in rp_str.index or len(grp) <= min_keep:
            kept_chunks.append(grp)
            continue
        day_risk = rp_str.loc[dt].reindex(grp["stock_code"]).to_numpy(dtype=float)
        # Keep stocks whose risk <= threshold (or NaN risk -> do not blindly drop)
        keep_mask = np.isnan(day_risk) | (day_risk <= threshold)
        if int(keep_mask.sum()) >= min_keep:
            sub = grp.loc[keep_mask].copy()
        else:
            # Retain the min_keep lowest-risk names
            order = np.argsort(np.where(np.isnan(day_risk), 0.5, day_risk))[:min_keep]
            sub = grp.iloc[order].copy()

        # Re-normalize target_weight to sum to 1.0
        if "target_weight" in sub.columns:
            w = pd.to_numeric(sub["target_weight"], errors="coerce").fillna(0.0)
            w_sum = float(w.sum())
            sub["target_weight"] = (w / w_sum) if w_sum > 0 else (1.0 / float(len(sub)))
        kept_chunks.append(sub)

    out = pd.concat(kept_chunks, ignore_index=True).drop(columns=["_sig_dt"]) if kept_chunks else signals.iloc[0:0].copy()
    n_before = int(len(signals))
    n_after = int(len(out))
    stats = {
        "enabled": True,
        "drop_top_pct": float(drop_top_pct),
        "rows_before": n_before,
        "rows_after": n_after,
        "excluded_pct": round((n_before - n_after) / max(n_before, 1), 4),
    }
    return out, stats
