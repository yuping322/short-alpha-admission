"""Frozen Low-Frequency CapWt/SqrtCap Pure-Equity Engines (2023-2026 OOS Audited).

Contract-aligned with SAA ``local_tushare`` datasets:
  - ``stock_daily``: uses ``pct_change`` (when present) or ``close`` for daily returns,
    ``amount_cny`` for 20d ADV >= 30M CNY liquidity gate.
  - ``daily_basic``: reads ``turnover_rate_f_pct`` (falling back to ``turnover_rate_f``
    or ``turnover_rate``), ``dv_ttm`` (falling back to ``dv_ratio``), ``circ_mv_cny``,
    ``pe_ttm``/``pe``, and ``pb``.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .review_calendar import ReviewCalendar, review_pools, strict_members
from .industry_signals import attach_industry

from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission.market_data.provider import MarketDataProvider

from .jq_complement_common import (
    apply_pool,
    attach_known_at,
    load_price_panel,
    mark_tradable_flags,
    signal_window,
    universe_codes,
    with_industry,
)
from .strategy_utils import (
    assign_capped_weights,
    every_n_sessions_mask,
    select_with_rank_buffer,
)

VERSION = "v1"
HOLD_DAYS = 30
DEFAULT_ADV_MIN_CNY = 30_000_000.0
DEFAULT_MAX_SINGLE_WEIGHT = 0.06
DEFAULT_MAX_INDUSTRY_WEIGHT = 0.20

E5_ID = "zz800_core4_sqrtcap_30d_v1"
E1_ID = "zz1800_div_lowto_capwt_30d_v1"
E4_ID = "dyn_c2c3_midcore_sqrtcap_30d_v1"


def _cs_zscore_winsor(series: pd.Series) -> pd.Series:
    vals = pd.to_numeric(series, errors="coerce").replace([np.inf, -np.inf], np.nan)
    valid = vals.dropna()
    if len(valid) < 5:
        return pd.Series(np.nan, index=series.index, dtype=float)
    lo = float(valid.quantile(0.01))
    hi = float(valid.quantile(0.99))
    clipped = vals.clip(lower=lo, upper=hi)
    std = float(clipped.std(ddof=0))
    if not np.isfinite(std) or std <= 1e-12:
        return pd.Series(0.0, index=series.index, dtype=float)
    return (clipped - float(clipped.mean())) / std


def _load_union_pool(
    provider: MarketDataProvider,
    pools: tuple[str, ...],
    start: str,
    end: str | None,
) -> tuple[list[str], pd.DataFrame]:
    all_codes: set[str] = set()
    histories: list[pd.DataFrame] = []
    for pool in pools:
        try:
            codes, hist = universe_codes(provider, pool, start, end)
        except Exception:
            continue
        all_codes.update(codes)
        if hist is not None and not hist.empty:
            histories.append(hist)
    if not histories:
        return sorted(all_codes), pd.DataFrame()
    merged_hist = pd.concat(histories, ignore_index=True).drop_duplicates()
    return sorted(all_codes), merged_hist


def _prepare_panel(
    provider: MarketDataProvider,
    pools: tuple[str, ...],
    start: str,
    end: str | None,
    *,
    lookback_days: int = 220,
    adv_min_cny: float = DEFAULT_ADV_MIN_CNY,
    replay: ReviewCalendar | None = None,
) -> pd.DataFrame:
    if replay is not None:
        codes, histories = review_pools(provider, pools, start, end)
    else:
        codes, history = _load_union_pool(provider, pools, start, end)
    panel, request = load_price_panel(
        provider,
        start,
        end,
        stock_codes=codes or None,
        lookback_days=lookback_days,
        require_basics=True,
    )
    if replay is not None:
        if panel.empty:
            raise ValueError("missing stock_daily for dividend replay")
        replay.check_coverage(panel.trade_date, end, 19, "stock_daily")
        panel = panel.loc[panel.trade_date.isin(replay.required_sessions(end, 19))].copy()
        for field in ("dv_ttm", "turnover_rate_f_pct", "circ_mv_cny"):
            if field not in panel:
                raise ValueError(f"missing dividend input {field}")
            warmup = 19 if field == "turnover_rate_f_pct" else 0
            replay.check_coverage(panel.loc[panel[field].notna(), "trade_date"], end, warmup, field)
    elif not panel.empty and not history.empty:
        panel = apply_pool(panel, history)
    if panel.empty:
        return panel
    panel = mark_tradable_flags(panel, provider)
    if replay is not None:
        panel = attach_industry(panel, provider, request)
    else:
        try:
            panel = with_industry(panel, provider, request)
        except Exception:
            if "industry_l2" not in panel.columns:
                panel["industry_l2"] = "UNKNOWN"
    if "industry_l2" not in panel.columns:
        panel["industry_l2"] = "UNKNOWN"

    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    # Daily return: prefer SAA stock_daily contract `pct_change` (in pct points) when valid
    if "pct_change" in panel.columns and pd.to_numeric(panel["pct_change"], errors="coerce").notna().any():
        panel["_ret1"] = pd.to_numeric(panel["pct_change"], errors="coerce") / 100.0
    else:
        adj = (
        pd.to_numeric(panel["adj_factor"], errors="coerce").fillna(1.0)
        if "adj_factor" in panel.columns
        else pd.Series(1.0, index=panel.index, dtype=float)
    )
        close = pd.to_numeric(panel["close"], errors="coerce") * adj
        panel["_ret1"] = close.groupby(panel["stock_code"]).pct_change(fill_method=None)

    panel["_var120"] = panel.groupby("stock_code")["_ret1"].transform(
        lambda s: s.rolling(120, min_periods=60).var(ddof=0)
    )

    # Turnover: align with SAA local_tushare contract (`turnover_rate_f_pct`) first
    turn_col = next(
        (c for c in ("turnover_rate_f_pct", "turnover_rate_f", "turnover_rate") if c in panel.columns),
        None,
    )
    if turn_col is not None:
        turn = pd.to_numeric(panel[turn_col], errors="coerce").clip(lower=0.0)
    else:
        turn = pd.Series(np.nan, index=panel.index, dtype=float)
    panel["_turn_ma20"] = turn.groupby(panel["stock_code"]).transform(
        lambda s: s.rolling(20, min_periods=10).mean()
    )
    panel["_turn_std10"] = turn.groupby(panel["stock_code"]).transform(
        lambda s: s.rolling(10, min_periods=5).std(ddof=0)
    )

    dv_col = next((c for c in ("dv_ttm", "dv_ratio") if c in panel.columns), None)
    if dv_col is not None:
        panel["_dv_ttm"] = pd.to_numeric(panel[dv_col], errors="coerce").fillna(0.0).clip(lower=0.0)
    else:
        panel["_dv_ttm"] = 0.0

    pe_col = next((c for c in ("pe_ttm", "pe") if c in panel.columns), None)
    pb_col = "pb" if "pb" in panel.columns else None
    ep = (1.0 / pd.to_numeric(panel[pe_col], errors="coerce").replace(0, np.nan)) if pe_col else pd.Series(np.nan, index=panel.index)
    bp = (1.0 / pd.to_numeric(panel[pb_col], errors="coerce").replace(0, np.nan)) if pb_col else pd.Series(np.nan, index=panel.index)
    panel["_ep_ttm"] = ep.where(np.isfinite(ep), np.nan)
    panel["_bp"] = bp.where(np.isfinite(bp), np.nan)

    not_st = ~panel["is_st"].fillna(False).astype(bool)
    not_excl = ~panel["excluded_board"].fillna(False).astype(bool)
    liq_ok = panel["amount_ma20"].fillna(0.0).ge(float(adv_min_cny))
    not_lim_up = panel["_ret1"].fillna(0.0).lt(0.095)
    panel["_eligible"] = not_st & not_excl & liq_ok & not_lim_up
    if replay is not None:
        panel["_eligible"] &= panel["amount_cny"].gt(0) & panel["volume_shares"].gt(0)
        if "is_suspended" in panel:
            panel["_eligible"] &= panel["is_suspended"].eq(False)
        panel = strict_members(signal_window(panel, start), histories, replay.required_sessions(end, 0))
    return panel


def _emit_weighted_signals(
    selected: pd.DataFrame,
    *,
    provider: MarketDataProvider,
    strategy_id: str,
    datasets: list[str],
    beta_tag: str,
    alpha_tag: str,
    weighting_mode: str,
    max_single_weight: float,
    max_industry_weight: float,
    rebalance_step: int = HOLD_DAYS,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()
    weighted_parts: list[pd.DataFrame] = []
    for _, grp in selected.groupby("trade_date", sort=True):
        day = grp.copy()
        day["target_weight"] = assign_capped_weights(
            day,
            mode=weighting_mode,
            mv_col="circ_mv_cny",
            industry_col="industry_l2",
            max_single_weight=max_single_weight,
            max_industry_weight=max_industry_weight,
        )
        weighted_parts.append(day)
    frame = pd.concat(weighted_parts, ignore_index=True)
    frame = attach_known_at(frame, provider, datasets)
    frame["score_raw"] = frame["score"]
    frame["rank_pct"] = frame.groupby("trade_date")["score"].rank(pct=True, method="average")
    signals = normalise_signals(
        frame.rename(columns={"trade_date": "signal_date"}),
        strategy_id,
        VERSION,
        HOLD_DAYS,
        "window",
        "local_contract_v1",
        strategy_id,
        entry_model="next_vwap",
    )
    signals["beta_tag"] = beta_tag
    signals["alpha_tag"] = alpha_tag
    signals["capacity_tag"] = "large"
    signals["defect_tags"] = ""
    signals["tranche_divisor"] = max(1, int(round(HOLD_DAYS / max(1, int(rebalance_step)))))
    daily = (
        frame.groupby("trade_date")
        .agg(
            n_names=("stock_code", "nunique"),
            gross_weight=("target_weight", "sum"),
        )
        .reset_index()
    )
    daily["strategy_id"] = strategy_id
    daily["strategy_version"] = VERSION
    daily["source_quality"] = "local_contract_v1"
    return signals, daily


def _score_core4_day(day: pd.DataFrame) -> pd.Series:
    z_dv = _cs_zscore_winsor(day["_dv_ttm"])
    z_to = -_cs_zscore_winsor(np.log1p(day["_turn_ma20"].clip(lower=0.0)))
    z_tstd = -_cs_zscore_winsor(np.log1p(day["_turn_std10"].clip(lower=0.0)))
    z_var = -_cs_zscore_winsor(np.log(day["_var120"].clip(lower=1e-10)))
    return pd.concat([z_dv, z_to, z_tstd, z_var], axis=1).mean(axis=1, skipna=True)


def _score_div_lowto_day(day: pd.DataFrame) -> pd.Series:
    z_dv = _cs_zscore_winsor(day["_dv_ttm"])
    z_to = -_cs_zscore_winsor(np.log1p(day["_turn_ma20"].clip(lower=0.0)))
    return pd.concat([z_dv, z_to], axis=1).mean(axis=1, skipna=True)


def _score_cardb_pure_day(day: pd.DataFrame) -> pd.Series:
    z_var = -_cs_zscore_winsor(np.log(day["_var120"].clip(lower=1e-10)))
    z_dv = _cs_zscore_winsor(day["_dv_ttm"])
    z_val = pd.concat([_cs_zscore_winsor(day["_ep_ttm"]), _cs_zscore_winsor(day["_bp"])], axis=1).mean(axis=1)
    z_tstd = -_cs_zscore_winsor(np.log1p(day["_turn_std10"].clip(lower=0.0)))
    return pd.concat([z_var, z_dv, z_val, z_tstd], axis=1).mean(axis=1, skipna=True)


def _assign_causal_c2c3_mask(
    ret_wide: pd.DataFrame,
    day: pd.Timestamp,
    eligible_codes: list[str],
    *,
    n_clusters: int = 5,
) -> set[str]:
    codes = [c for c in eligible_codes if c in ret_wide.columns]
    if len(codes) < n_clusters * 3 or day not in ret_wide.index:
        return set(codes)
    hist = ret_wide.loc[ret_wide.index <= day, codes].tail(120)
    if len(hist) < 60:
        return set(codes)
    valid_cols = hist.columns[hist.notna().sum(axis=0) >= 60].tolist()
    if len(valid_cols) < n_clusters * 3:
        return set(valid_cols)
    X = hist[valid_cols].fillna(0.0).to_numpy(dtype=float).T
    vol = np.std(X, axis=1)
    X_std = X - X.mean(axis=1, keepdims=True)
    norms = np.linalg.norm(X_std, axis=1, keepdims=True)
    X_norm = np.divide(X_std, np.where(norms > 1e-12, norms, 1.0))

    u, s, _ = np.linalg.svd(X_norm, full_matrices=False)
    k_svd = min(5, u.shape[1])
    emb = u[:, :k_svd] * s[:k_svd]
    order = np.argsort(vol)
    init_idx = [order[int(q * (len(order) - 1))] for q in np.linspace(0.1, 0.9, n_clusters)]
    centroids = emb[init_idx].copy()

    labels = np.zeros(len(valid_cols), dtype=int)
    for _ in range(15):
        dists = np.linalg.norm(emb[:, None, :] - centroids[None, :, :], axis=2)
        new_labels = np.argmin(dists, axis=1)
        if np.array_equal(new_labels, labels):
            break
        labels = new_labels
        for k in range(n_clusters):
            members = emb[labels == k]
            if len(members) > 0:
                centroids[k] = members.mean(axis=0)

    cluster_vol = {
        k: float(vol[labels == k].mean()) if np.any(labels == k) else float("inf")
        for k in range(n_clusters)
    }
    ranked_clusters = [k for k, _ in sorted(cluster_vol.items(), key=lambda kv: kv[1])]
    c2c3 = set(ranked_clusters[1:3])
    return {code for code, lab in zip(valid_cols, labels) if lab in c2c3}


def build_zz800_core4_sqrtcap_30d(
    root,
    start: str,
    end: str | None = None,
    *,
    data_provider: MarketDataProvider,
    top_n: int = 35,
    exit_rank: int = 70,
    rebalance_step: int = HOLD_DAYS,
    adv_min_cny: float = DEFAULT_ADV_MIN_CNY,
    max_single_weight: float = DEFAULT_MAX_SINGLE_WEIGHT,
    max_industry_weight: float = DEFAULT_MAX_INDUSTRY_WEIGHT,
    review_calendar: ReviewCalendar | None = None,
    **kwargs,
):
    del root, kwargs
    panel = _prepare_panel(data_provider, ("csi300", "csi500"), start, end, lookback_days=220, adv_min_cny=adv_min_cny)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    window = signal_window(panel, start)
    if window.empty:
        return pd.DataFrame(), pd.DataFrame()
    mask = review_calendar.mask if review_calendar is not None else every_n_sessions_mask
    rebal_days = sorted(window.loc[mask(window["trade_date"], step=rebalance_step), "trade_date"].unique())

    scored_parts: list[pd.DataFrame] = []
    for day in rebal_days:
        sub = window.loc[window["trade_date"].eq(day) & window["_eligible"]].copy()
        if len(sub) < 10:
            continue
        sub["score"] = _score_core4_day(sub)
        sub = sub.dropna(subset=["score"])
        if len(sub) < 10:
            continue
        scored_parts.append(sub[["trade_date", "stock_code", "score", "circ_mv_cny", "industry_l2"]])
    if not scored_parts:
        return pd.DataFrame(), pd.DataFrame()
    selected = select_with_rank_buffer(pd.concat(scored_parts, ignore_index=True), top_n=top_n, exit_rank=exit_rank, score_col="score")
    return _emit_weighted_signals(
        selected,
        provider=data_provider,
        strategy_id=E5_ID,
        datasets=["stock_daily", "daily_basic", "universe_csi300_pit", "universe_csi500_pit", "industry_pit", "stock_basic"],
        beta_tag="zz800_sqrtcap",
        alpha_tag="core4_div_lowto_tstd_lowvar",
        weighting_mode="sqrt_circ_mv",
        max_single_weight=max_single_weight,
        max_industry_weight=max_industry_weight,
        rebalance_step=rebalance_step,
    )


def build_zz1800_div_lowto_capwt_30d(
    root,
    start: str,
    end: str | None = None,
    *,
    data_provider: MarketDataProvider,
    top_n: int = 40,
    exit_rank: int = 80,
    rebalance_step: int = HOLD_DAYS,
    adv_min_cny: float = DEFAULT_ADV_MIN_CNY,
    max_single_weight: float = DEFAULT_MAX_SINGLE_WEIGHT,
    max_industry_weight: float = DEFAULT_MAX_INDUSTRY_WEIGHT,
    review_calendar: ReviewCalendar | None = None,
    **kwargs,
):
    del root, kwargs
    replay = review_calendar if review_calendar is not None and review_calendar.strict_replay else None
    panel = _prepare_panel(
        data_provider, ("csi300", "csi500", "csi1000"), start, end, lookback_days=120,
        adv_min_cny=adv_min_cny, replay=replay,
    )
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    window = signal_window(panel, start)
    if window.empty:
        return pd.DataFrame(), pd.DataFrame()
    mask = review_calendar.mask if review_calendar is not None else every_n_sessions_mask
    rebal_days = sorted(window.loc[mask(window["trade_date"], step=rebalance_step), "trade_date"].unique())

    scored_parts: list[pd.DataFrame] = []
    for day in rebal_days:
        sub = window.loc[window["trade_date"].eq(day) & window["_eligible"]].copy()
        if len(sub) < 10:
            continue
        sub["score"] = _score_div_lowto_day(sub)
        sub = sub.dropna(subset=["score"])
        if len(sub) < 10:
            continue
        scored_parts.append(sub[["trade_date", "stock_code", "score", "circ_mv_cny", "industry_l2"]])
    if not scored_parts:
        return pd.DataFrame(), pd.DataFrame()
    selected = select_with_rank_buffer(pd.concat(scored_parts, ignore_index=True), top_n=top_n, exit_rank=exit_rank, score_col="score")
    return _emit_weighted_signals(
        selected,
        provider=data_provider,
        strategy_id=E1_ID,
        datasets=["stock_daily", "daily_basic", "universe_csi300_pit", "universe_csi500_pit", "universe_csi1000_pit", "industry_pit", "stock_basic"],
        beta_tag="zz1800_capwt",
        alpha_tag="div_lowto_2f",
        weighting_mode="circ_mv",
        max_single_weight=max_single_weight,
        max_industry_weight=max_industry_weight,
        rebalance_step=rebalance_step,
    )


def build_dyn_c2c3_midcore_sqrtcap_30d(
    root,
    start: str,
    end: str | None = None,
    *,
    data_provider: MarketDataProvider,
    top_n: int = 30,
    exit_rank: int = 60,
    rebalance_step: int = HOLD_DAYS,
    adv_min_cny: float = DEFAULT_ADV_MIN_CNY,
    max_single_weight: float = DEFAULT_MAX_SINGLE_WEIGHT,
    max_industry_weight: float = DEFAULT_MAX_INDUSTRY_WEIGHT,
    review_calendar: ReviewCalendar | None = None,
    **kwargs,
):
    del root, kwargs
    panel = _prepare_panel(data_provider, ("csi300", "csi500", "csi1000"), start, end, lookback_days=220, adv_min_cny=adv_min_cny)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    ret_wide = panel.pivot_table(index="trade_date", columns="stock_code", values="_ret1").sort_index()
    window = signal_window(panel, start)
    if window.empty:
        return pd.DataFrame(), pd.DataFrame()
    mask = review_calendar.mask if review_calendar is not None else every_n_sessions_mask
    rebal_days = sorted(window.loc[mask(window["trade_date"], step=rebalance_step), "trade_date"].unique())

    scored_parts: list[pd.DataFrame] = []
    cached_quarter: tuple[int, int] | None = None
    cached_c2c3: set[str] = set()
    for day in rebal_days:
        ts = pd.Timestamp(day)
        sub = window.loc[window["trade_date"].eq(day) & window["_eligible"]].copy()
        if len(sub) < 15:
            continue
        q_key = (ts.year, (ts.month - 1) // 3)
        if q_key != cached_quarter:
            cached_c2c3 = _assign_causal_c2c3_mask(ret_wide, ts, sub["stock_code"].astype(str).tolist())
            cached_quarter = q_key
        sub_c = sub.loc[sub["stock_code"].astype(str).isin(cached_c2c3)].copy()
        if len(sub_c) < 10:
            continue
        sub_c["score"] = _score_cardb_pure_day(sub_c)
        sub_c = sub_c.dropna(subset=["score"])
        if len(sub_c) < 10:
            continue
        scored_parts.append(sub_c[["trade_date", "stock_code", "score", "circ_mv_cny", "industry_l2"]])
    if not scored_parts:
        return pd.DataFrame(), pd.DataFrame()
    selected = select_with_rank_buffer(pd.concat(scored_parts, ignore_index=True), top_n=top_n, exit_rank=exit_rank, score_col="score")
    return _emit_weighted_signals(
        selected,
        provider=data_provider,
        strategy_id=E4_ID,
        datasets=["stock_daily", "daily_basic", "universe_csi300_pit", "universe_csi500_pit", "universe_csi1000_pit", "industry_pit", "stock_basic"],
        beta_tag="dyn_c2c3_sqrtcap",
        alpha_tag="midcore_var_dv_val_tstd",
        weighting_mode="sqrt_circ_mv",
        max_single_weight=max_single_weight,
        max_industry_weight=max_industry_weight,
        rebalance_step=rebalance_step,
    )


__all__ = [
    "E1_ID",
    "E4_ID",
    "E5_ID",
    "HOLD_DAYS",
    "VERSION",
    "build_dyn_c2c3_midcore_sqrtcap_30d",
    "build_zz1800_div_lowto_capwt_30d",
    "build_zz800_core4_sqrtcap_30d",
]
