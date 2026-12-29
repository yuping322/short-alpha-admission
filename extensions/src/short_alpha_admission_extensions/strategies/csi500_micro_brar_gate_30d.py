"""CSI 500 Non-Fundamental Microstructure + BR-AR Interaction + Sparse Landmine Pre-Gate Strategy.

9-Year True-PIT Verified (2018-02-01..2026-12-18, CSI 500 PIT, SqrtCap, 30M ADV, SW Ind<=20%, Stock<=6%):
- Purely non-fundamental: down-day moneyflow dip accumulation (`t3_dip_accum_ts_20d`) +
  60d turnover stability (`t2_to_cv_60d`, toggleable via `include_to_cv`) +
  4 cross-sectional BR-AR (26d) sentiment interaction terms (`ind_lowlu`, `low_idiomom`,
  `mf_dip`, `low_clvstd` x `br26 - ar26`), causally smoothed with 10-day EMA.
- Pre-selection sparse landmine hard gate (before rank buffer): excludes top 5% positive
  20d limit-up count or 20d LHB turnover/circ_mv ratio.
- Zero external dependencies, 0-seed deterministic, strictly causal (`T_after_close -> next_vwap`).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission.market_data.contracts import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider

from .jq_complement_common import (
    apply_pool,
    attach_known_at,
    load_price_panel,
    mark_tradable_flags,
    read_dataset,
    signal_window,
    universe_codes,
    with_industry,
)
from .strategy_utils import (
    assign_capped_weights,
    every_n_sessions_mask,
    select_with_rank_buffer,
)

STRATEGY_ID = "csi500_micro_brar_gate_30d_v1"
VERSION = "v1"
HOLD_DAYS = 30
DEFAULT_TOP_N = 30
DEFAULT_EXIT_RANK = 90
DEFAULT_ADV_MIN_CNY = 30_000_000.0
DEFAULT_MAX_SINGLE_WEIGHT = 0.06
DEFAULT_MAX_INDUSTRY_WEIGHT = 0.20
DEFAULT_EMA_SPAN = 10
DEFAULT_GATE_QUANTILE = 0.95


def _cs_zscore_winsor(series: pd.Series, clip_q: float = 0.01) -> pd.Series:
    vals = pd.to_numeric(series, errors="coerce").replace([np.inf, -np.inf], np.nan)
    valid = vals.dropna()
    if len(valid) < 5:
        return pd.Series(np.nan, index=series.index, dtype=float)
    lo = float(valid.quantile(clip_q))
    hi = float(valid.quantile(1.0 - clip_q))
    clipped = vals.clip(lower=lo, upper=hi)
    std = float(clipped.std(ddof=0))
    if not np.isfinite(std) or std <= 1e-12:
        return pd.Series(0.0, index=series.index, dtype=float)
    return (clipped - float(clipped.mean())) / std


def _cs_rank_pct(series: pd.Series) -> pd.Series:
    vals = pd.to_numeric(series, errors="coerce").replace([np.inf, -np.inf], np.nan)
    return vals.rank(pct=True, method="average")


def _attach_moneyflow(
    panel: pd.DataFrame,
    provider: MarketDataProvider,
    request: DataRequest,
) -> tuple[pd.DataFrame, bool]:
    keys = ["stock_code", "trade_date"]
    mf = read_dataset(provider, "moneyflow", request).copy()
    if mf.empty:
        return panel.assign(_mf_net_cny=np.nan, _mf_source="unavailable"), False
    mf["trade_date"] = pd.to_datetime(mf["trade_date"])

    def amount(name):
        # Raw Tushare amounts are in ten thousands of yuan, never lots.
        actual = pd.to_numeric(
            mf.get(name + "_cny", pd.Series(np.nan, index=mf.index)), errors="coerce"
        )
        if name in mf:
            actual = actual.fillna(pd.to_numeric(mf[name], errors="coerce") * 10_000)
        return actual

    large = (
        amount("buy_lg_amount")
        + amount("buy_elg_amount")
        - amount("sell_lg_amount")
        - amount("sell_elg_amount")
    )
    proxy = amount("net_mf_amount")
    mf["_mf_net_cny"] = large.fillna(proxy)
    mf["_mf_source"] = np.select(
        [large.notna(), proxy.notna()], ["large", "total_proxy"], default="unavailable"
    )
    out = panel.merge(
        mf[keys + ["_mf_net_cny", "_mf_source"]], on=keys, how="left", validate="1:1"
    )
    out["_mf_source"] = out["_mf_source"].fillna("unavailable")
    return out, bool(out["_mf_net_cny"].notna().any())


def _attach_lhb_amount(
    panel: pd.DataFrame, provider: MarketDataProvider, request: DataRequest
) -> tuple[pd.DataFrame, bool]:
    keys = ["stock_code", "trade_date"]
    lhb = read_dataset(provider, "lhb_detail_summary", request).copy()
    covered = pd.to_datetime(list(lhb.attrs.get("covered_dates", ())))
    if lhb.empty:
        known = panel.trade_date.isin(covered)
        return panel.assign(
            _lhb_amt_cny=0.0, _lhb_source=np.where(known, "no_event", "unavailable")
        ), bool(known.any())
    lhb["trade_date"] = pd.to_datetime(lhb["trade_date"])
    if "event_id" in lhb and lhb["event_id"].notna().all():
        lhb = lhb.drop_duplicates()
        if lhb.duplicated(keys + ["event_id"]).any():
            raise ValueError("conflicting LHB event")
    # Gross turnover is the specified measure. Retain the legacy absolute net proxy.
    values = pd.Series(np.nan, index=lhb.index)
    for col in ("amount_cny", "l_amount_cny", "l_amount", "amount"):
        if col in lhb:
            values = values.fillna(pd.to_numeric(lhb[col], errors="coerce"))
    net = pd.to_numeric(
        lhb.get("net_buy_cny", pd.Series(np.nan, index=lhb.index)), errors="coerce"
    )
    lhb["_lhb_amt_cny"] = values.fillna(net).abs()
    lhb["_lhb_source"] = np.select(
        [values.notna(), net.notna()], ["turnover", "net_proxy"], default="unavailable"
    )
    agg = lhb.groupby(keys, as_index=False).agg(
        _lhb_amt_cny=("_lhb_amt_cny", "sum"),
        _lhb_source=("_lhb_source", lambda g: "|".join(sorted(set(g)))),
    )
    out = panel.merge(agg, on=keys, how="left", validate="1:1")
    out["_lhb_amt_cny"] = out["_lhb_amt_cny"].fillna(0.0)
    available = bool(lhb["_lhb_amt_cny"].notna().any())
    known = out.trade_date.isin(covered) | out.trade_date.isin(lhb.trade_date)
    out["_lhb_source"] = out["_lhb_source"].fillna(
        pd.Series(np.where(known, "no_event", "unavailable"), index=out.index)
    )
    return out, available


def _compute_features_and_score(
    panel: pd.DataFrame,
    *,
    include_to_cv: bool = True,
    ema_span: int = DEFAULT_EMA_SPAN,
    gate_quantile: float = DEFAULT_GATE_QUANTILE,
) -> pd.DataFrame:
    """Compute strictly causal features, BR-AR interactions, EMA smoothing, and pre-gate."""
    df = panel.sort_values(["stock_code", "trade_date"]).copy()
    g = df.groupby("stock_code", sort=False)

    close = pd.to_numeric(df["close"], errors="coerce")
    open_px = pd.to_numeric(df["open"], errors="coerce") if "open" in df.columns else close
    high = pd.to_numeric(df["high"], errors="coerce") if "high" in df.columns else close
    low = pd.to_numeric(df["low"], errors="coerce") if "low" in df.columns else close
    pre_close = (
        pd.to_numeric(df["pre_close"], errors="coerce")
        if "pre_close" in df.columns
        else g["close"].shift(1)
    )
    if "pct_change" in df.columns:
        ret1 = pd.to_numeric(df["pct_change"], errors="coerce") / 100.0
    else:
        ret1 = close / pre_close.replace(0.0, np.nan) - 1.0
    df["_ret1"] = ret1

    # Liquidity ADV20
    amt = pd.to_numeric(df["amount_cny"], errors="coerce").fillna(0.0)
    df["adv20"] = amt.groupby(df["stock_code"]).transform(lambda s: s.rolling(20, min_periods=10).mean())

    # Circulating market cap
    mv = pd.to_numeric(df["circ_mv_cny"], errors="coerce")
    df["circ_mv_cny"] = mv

    # 1. Turnover CV 60d (lower is better -> negate)
    turn_col = next(
        (c for c in ("turnover_rate_f_pct", "turnover_rate_f", "turnover_rate") if c in df.columns),
        None,
    )
    if turn_col is not None:
        turn = pd.to_numeric(df[turn_col], errors="coerce").clip(lower=0.0)
        t_ma60 = turn.groupby(df["stock_code"]).transform(lambda s: s.rolling(60, min_periods=30).mean())
        t_sd60 = turn.groupby(df["stock_code"]).transform(lambda s: s.rolling(60, min_periods=30).std())
        df["_f_to_cv60"] = -(t_sd60 / t_ma60.replace(0.0, np.nan))
    else:
        df["_f_to_cv60"] = np.nan

    # 2. Moneyflow dip accumulation 20d (down-day net inflow / circ_mv)
    mf_ratio = pd.to_numeric(df["_mf_net_cny"], errors="coerce") / mv.replace(0.0, np.nan)
    dip_mf = mf_ratio.where(ret1 < 0.0, 0.0).where(mf_ratio.notna(), np.nan)
    df["_f_dip_accum20"] = dip_mf.groupby(df["stock_code"]).transform(
        lambda s: s.rolling(20, min_periods=10).mean()
    )

    # 3. CLV std 20d
    hl = (high - low).replace(0.0, np.nan)
    clv = ((close - low) - (high - close)) / hl
    df["_f_clv_std20"] = clv.groupby(df["stock_code"]).transform(lambda s: s.rolling(20, min_periods=10).std())

    # 4. BR-AR 26d sentiment spread (BR26 - AR26)
    br_num = (high - pre_close).clip(lower=0.0).groupby(df["stock_code"]).transform(
        lambda s: s.rolling(26, min_periods=15).sum()
    )
    br_den = (pre_close - low).clip(lower=0.0).groupby(df["stock_code"]).transform(
        lambda s: s.rolling(26, min_periods=15).sum()
    ).replace(0.0, np.nan)
    ar_num = (high - open_px).clip(lower=0.0).groupby(df["stock_code"]).transform(
        lambda s: s.rolling(26, min_periods=15).sum()
    )
    ar_den = (open_px - low).clip(lower=0.0).groupby(df["stock_code"]).transform(
        lambda s: s.rolling(26, min_periods=15).sum()
    ).replace(0.0, np.nan)
    df["_f_brar26"] = ((br_num / br_den) - (ar_num / ar_den)).clip(lower=-5.0, upper=5.0)

    # 5. Limit-up indicator (causal T_close) & 5d industry limit-up ratio & 20d stock limit-up count
    if "up_limit" in df.columns:
        up_lim = pd.to_numeric(df["up_limit"], errors="coerce")
        is_lu = (close >= up_lim * 0.999).where(up_lim.gt(0), ret1 >= 0.097)
    else:
        is_lu = ret1 >= 0.097
    df["_is_lu"] = is_lu.astype(float)
    df["_stk_lu_cnt20"] = df.groupby("stock_code")["_is_lu"].transform(
        lambda s: s.rolling(20, min_periods=5).sum()
    )
    ind_col = "industry_l2" if "industry_l2" in df.columns else None
    if ind_col is not None:
        df["_ind_lu_1d"] = df.groupby(["trade_date", ind_col])["_is_lu"].transform("mean")
    else:
        df["_ind_lu_1d"] = df.groupby("trade_date")["_is_lu"].transform("mean")
    df["_f_ind_lu5"] = df.groupby("stock_code")["_ind_lu_1d"].transform(
        lambda s: s.rolling(5, min_periods=3).mean()
    )

    # 6. Idiosyncratic 20d momentum (stock 20d ret - cross-sectional median)
    from .factor_utils import attach_adjusted_close
    adjusted = attach_adjusted_close(df)["adj_close"]
    df["_ret20"] = adjusted / adjusted.groupby(df.stock_code).shift(20).replace(0.0, np.nan) - 1.0
    df["_f_idiomom20"] = df["_ret20"] - df.groupby("trade_date")["_ret20"].transform("median")

    # 7. Sparse LHB 20d amount/circ_mv ratio
    lhb_ratio = pd.to_numeric(df["_lhb_amt_cny"], errors="coerce").fillna(0.0) / mv.replace(0.0, np.nan)
    df["_stk_lhb_mv20"] = lhb_ratio.groupby(df["stock_code"]).transform(
        lambda s: s.rolling(20, min_periods=5).sum()
    )

    # Cross-sectional composite score per trade_date
    def _score_one_day(day: pd.DataFrame) -> pd.Series:
        r_brar = _cs_rank_pct(day["_f_brar26"])

        # Single core
        single_parts = []
        if day["_f_dip_accum20"].notna().sum() >= 5:
            single_parts.append(_cs_zscore_winsor(day["_f_dip_accum20"]))
        if include_to_cv and day["_f_to_cv60"].notna().sum() >= 5:
            single_parts.append(_cs_zscore_winsor(day["_f_to_cv60"]))
        s_single = (
            pd.concat(single_parts, axis=1).mean(axis=1, skipna=True)
            if single_parts
            else pd.Series(np.nan, index=day.index, dtype=float)
        )

        # BR-AR interaction layer
        inter_parts = [
            _cs_zscore_winsor(_cs_rank_pct(-day["_f_ind_lu5"]) * r_brar),
            _cs_zscore_winsor(_cs_rank_pct(-day["_f_idiomom20"]) * r_brar),
            _cs_zscore_winsor(_cs_rank_pct(-day["_f_clv_std20"]) * r_brar),
        ]
        if day["_f_dip_accum20"].notna().sum() >= 5:
            inter_parts.append(_cs_zscore_winsor(_cs_rank_pct(day["_f_dip_accum20"]) * r_brar))
        s_inter = pd.concat(inter_parts, axis=1).mean(axis=1, skipna=True)

        if s_single.notna().sum() >= 5 and s_inter.notna().sum() >= 5:
            return 0.5 * _cs_zscore_winsor(s_single) + 0.5 * _cs_zscore_winsor(s_inter)
        if s_inter.notna().sum() >= 5:
            return _cs_zscore_winsor(s_inter)
        return _cs_zscore_winsor(s_single)

    df["_raw_score"] = df.groupby("trade_date", group_keys=False).apply(_score_one_day, include_groups=False)

    # Causal EMA smoothing per stock (zero lookahead)
    if ema_span > 1:
        min_p = max(3, ema_span // 2)
        df["score"] = df.groupby("stock_code")["_raw_score"].transform(
            lambda s: s.ewm(span=ema_span, min_periods=min_p).mean()
        )
    else:
        df["score"] = df["_raw_score"]

    # Sparse Landmine Pre-Gate (applied BEFORE rank buffer!)
    def _gate_one_day(day: pd.DataFrame) -> pd.Series:
        lu = day["_stk_lu_cnt20"]
        lhb = day["_stk_lhb_mv20"]
        bad = pd.Series(False, index=day.index)
        pos_lu = lu[lu > 0]
        if len(pos_lu) >= 5:
            thr_lu = float(pos_lu.quantile(gate_quantile))
            bad = bad | ((lu > thr_lu) & (lu > 0))
        pos_lhb = lhb[lhb > 0]
        if len(pos_lhb) >= 5:
            thr_lhb = float(pos_lhb.quantile(gate_quantile))
            bad = bad | ((lhb > thr_lhb) & (lhb > 0))
        return bad

    df["_is_landmine"] = df.groupby("trade_date", group_keys=False).apply(_gate_one_day, include_groups=False)
    df.loc[df["_is_landmine"], "score"] = np.nan
    return df


def build_csi500_micro_brar_gate_30d(
    start: str,
    end: str | None = None,
    *,
    data_provider: MarketDataProvider,
    top_n: int = DEFAULT_TOP_N,
    exit_rank: int = DEFAULT_EXIT_RANK,
    rebalance_sessions: int = HOLD_DAYS,
    adv_min_cny: float = DEFAULT_ADV_MIN_CNY,
    max_single_weight: float = DEFAULT_MAX_SINGLE_WEIGHT,
    max_industry_weight: float = DEFAULT_MAX_INDUSTRY_WEIGHT,
    include_to_cv: bool = True,
    ema_span: int = DEFAULT_EMA_SPAN,
    gate_quantile: float = DEFAULT_GATE_QUANTILE,
    weighting_mode: str = "sqrt_circ_mv",
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build strictly causal CSI 500 Microstructure + BR-AR + Landmine Pre-Gate signals."""
    codes, history = universe_codes(data_provider, "csi500", start, end)
    if not codes:
        return pd.DataFrame(), pd.DataFrame()

    panel, request = load_price_panel(
        data_provider,
        start,
        end,
        stock_codes=codes,
        lookback_days=140,
        require_basics=True,
    )
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    panel = apply_pool(panel, history)
    panel = with_industry(panel, data_provider, request)
    panel = mark_tradable_flags(panel, data_provider)
    panel, has_mf = _attach_moneyflow(panel, data_provider, request)
    panel, has_lhb = _attach_lhb_amount(panel, data_provider, request)

    if "up_limit" not in panel:
        limits = read_dataset(data_provider,"stk_limit",request)
        if not limits.empty and "up_limit" in limits:
            panel = panel.merge(limits[["trade_date","stock_code","up_limit"]],on=["trade_date","stock_code"],how="left",validate="1:1")
    scored = _compute_features_and_score(
        panel,
        include_to_cv=include_to_cv,
        ema_span=ema_span,
        gate_quantile=gate_quantile,
    )
    scored = signal_window(scored, start)
    if scored.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Eligibility filter (tradable, non-ST, ADV20 >= 30M, positive circ_mv, finite score)
    elig_mask = (
        scored["score"].notna()
        & ~scored["is_st"].fillna(True).astype(bool)
        & ~scored["excluded_board"].fillna(True).astype(bool)
        & (scored["adv20"] >= float(adv_min_cny))
        & (scored["circ_mv_cny"] > 0.0)
    )
    if "volume_shares" in scored:
        elig_mask &= scored.volume_shares.gt(0)
    if "is_tradable" in scored.columns:
        elig_mask = elig_mask & scored["is_tradable"].fillna(True).astype(bool)
    eligible = scored.loc[elig_mask].copy()
    if eligible.empty:
        return pd.DataFrame(), pd.DataFrame()

    rebal_mask = every_n_sessions_mask(scored["trade_date"], step=rebalance_sessions)
    rebal_panel = eligible.loc[rebal_mask.reindex(eligible.index)].copy()
    if rebal_panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    selected = select_with_rank_buffer(
        rebal_panel,
        score_col="score",
        top_n=top_n,
        exit_rank=exit_rank,
    )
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

    datasets = ["stock_daily", "daily_basic", "universe_csi500_pit", "industry_pit", "stock_basic"]
    if has_mf:
        datasets.append("moneyflow")
    if has_lhb:
        datasets.append("lhb_detail_summary")
    frame = attach_known_at(frame, data_provider, datasets)
    frame["score_raw"] = frame["score"]
    frame["rank_pct"] = frame.groupby("trade_date")["score"].rank(pct=True, method="average")

    signals = normalise_signals(
        frame.rename(columns={"trade_date": "signal_date"}),
        STRATEGY_ID,
        VERSION,
        HOLD_DAYS,
        "window",
        "local_contract_v1",
        STRATEGY_ID,
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "csi500_sqrtcap_micro_brar"
    signals["alpha_tag"] = "micro_dip_accum_brar_gate"
    signals["capacity_tag"] = "large"
    mf_tag = ("mf:" + signals["_mf_source"]).where(
        signals["_mf_source"].ne("large"), ""
    )
    lhb_tag = ("lhb:" + signals["_lhb_source"]).where(
        ~signals["_lhb_source"].isin(["turnover", "no_event"]), ""
    )
    signals["defect_tags"] = (mf_tag + "|" + lhb_tag).str.strip("|")
    signals["tranche_divisor"] = max(
        1, int(round(HOLD_DAYS / max(1, int(rebalance_sessions))))
    )

    daily = (
        frame.groupby("trade_date")
        .agg(
            n_names=("stock_code", "nunique"),
            gross_weight=("target_weight", "sum"),
        )
        .reset_index()
    )
    daily["strategy_id"] = STRATEGY_ID
    daily["strategy_version"] = VERSION
    daily["source_quality"] = "local_contract_v1"
    for field in ("_mf_source", "_lhb_source"):
        daily[field] = daily.trade_date.map(panel.groupby("trade_date")[field].agg(lambda g:"|".join(sorted(set(g)))))
    return signals, daily
