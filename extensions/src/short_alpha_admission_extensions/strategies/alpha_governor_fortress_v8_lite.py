"""Alpha-Governor v8.0 pure-equity fortress strategy (``alpha_governor_fortress_v8_lite``).

Self-contained, zero-external-dependency, zero-seed deterministic SAA port of the
Alpha-Governor v8.0 pure-equity strategy:
- Engines: ``"eq_blend"`` (default), ``"static9_invvol_ir"``, ``"ind_roe_2d"``
- Strict PIT liquidity floor: ``min_amount_cny=30_000_000.0`` (30M ADV)
- Weighting: ``sqrt_cap`` (``Sqrt(circ_mv)``) with 6% single-name cap and 20% industry cap
- Low-turnover buffer: ``top_n=30``, ``exit_rank=80``, ``max_monthly_turnover=0.25``
- Holding period: ``hold_days=20``, entry model ``"next_vwap"``, ``default_weight=0.0``
"""

from __future__ import annotations

import math
from typing import Any, Mapping

import numpy as np
import pandas as pd

from short_alpha_admission.market_data import DataRequest

from .jq_complement_common import emit_signals

STRATEGY_ID = "alpha_governor_fortress_v8_lite"
STRATEGY_VERSION = "v1"
HOLD_DAYS = 20
SUPPORTED_ENGINES = frozenset({"eq_blend", "static9_invvol_ir", "ind_roe_2d"})


def _zscore(series: pd.Series) -> pd.Series:
    vals = pd.to_numeric(series, errors="coerce")
    std = float(vals.std(ddof=0)) if vals.notna().sum() >= 2 else 0.0
    if not math.isfinite(std) or std <= 1e-12:
        return pd.Series(0.0, index=series.index, dtype=float)
    mean = float(vals.mean())
    return ((vals - mean) / std).clip(-3.0, 3.0).fillna(0.0)


def _rank_pct(series: pd.Series, ascending: bool = True) -> pd.Series:
    vals = pd.to_numeric(series, errors="coerce")
    if vals.notna().sum() == 0:
        return pd.Series(0.5, index=series.index, dtype=float)
    return vals.rank(pct=True, ascending=ascending).fillna(0.5)


def _apply_caps_deterministic(
    raw_weights: pd.Series,
    industries: pd.Series,
    *,
    max_single_weight: float = 0.06,
    max_industry_weight: float = 0.20,
    max_iters: int = 15,
) -> pd.Series:
    """Deterministically project positive weights onto single-name and industry caps."""
    w = raw_weights.astype(float).clip(lower=0.0).copy()
    total = float(w.sum())
    if total <= 1e-12:
        return pd.Series(0.0, index=w.index, dtype=float)
    w /= total
    n = len(w)
    eff_max_single = max(max_single_weight, 1.0 / max(1, n))

    for _ in range(max_iters):
        # Single-name cap
        w = w.clip(upper=eff_max_single)
        # Industry cap
        ind_sums = w.groupby(industries).transform("sum")
        scale = (max_industry_weight / ind_sums.replace(0.0, np.nan)).clip(upper=1.0).fillna(1.0)
        w *= scale
        s = float(w.sum())
        if s <= 1e-12:
            break
        deficit = 1.0 - s
        if deficit <= 1e-6:
            break
        ind_sums_now = w.groupby(industries).transform("sum")
        headroom = (w < eff_max_single - 1e-9) & (ind_sums_now < max_industry_weight - 1e-9)
        if not bool(headroom.any()):
            break
        add_base = w.where(headroom, 0.0)
        base_sum = float(add_base.sum())
        if base_sum <= 1e-12:
            break
        w = w + deficit * (add_base / base_sum)

    final_sum = float(w.sum())
    if final_sum > 1e-12:
        w = w / final_sum
    return w


def score_fortress_cross_section(
    frame: pd.DataFrame,
    *,
    engine: str = "eq_blend",
) -> pd.Series:
    """Compute zero-seed deterministic Alpha-Governor v8 composite score on one cross-section."""
    if engine not in SUPPORTED_ENGINES:
        raise ValueError(f"unsupported engine={engine!r}; expected one of {sorted(SUPPORTED_ENGINES)}")

    # Slow ballast leg (value + quality + dividend + low turnover + low volatility)
    ep = 1.0 / pd.to_numeric(frame.get("pe_ttm", pd.Series(np.nan, index=frame.index)), errors="coerce").replace(0.0, np.nan)
    ep = ep.where(ep > 0.0, 0.0)
    bp = 1.0 / pd.to_numeric(frame.get("pb", pd.Series(np.nan, index=frame.index)), errors="coerce").replace(0.0, np.nan)
    bp = bp.where(bp > 0.0, 0.0)
    dv = pd.to_numeric(frame.get("dv_ttm", pd.Series(0.0, index=frame.index)), errors="coerce").fillna(0.0).clip(0.0, 10.0)
    turn = pd.to_numeric(
        frame.get("turnover_rate_f_pct", frame.get("turnover_rate", pd.Series(np.nan, index=frame.index))),
        errors="coerce",
    )
    vol20 = pd.to_numeric(frame.get("vol20", pd.Series(np.nan, index=frame.index)), errors="coerce")
    ret20 = pd.to_numeric(frame.get("ret20", pd.Series(0.0, index=frame.index)), errors="coerce").fillna(0.0)
    roe = (
        pd.to_numeric(frame.get("roe_ttm", pd.Series(np.nan, index=frame.index)), errors="coerce")
        .fillna(ep / bp.replace(0.0, np.nan))
        .fillna(0.0)
    )

    static9_score = (
        0.20 * _zscore(ep)
        + 0.15 * _zscore(bp)
        + 0.15 * _zscore(dv)
        + 0.20 * _zscore(roe)
        + 0.15 * (-_zscore(turn))
        + 0.15 * (-_zscore(vol20))
    )
    ind_roe_2d = (
        0.40 * _rank_pct(roe, ascending=True)
        + 0.25 * _rank_pct(ep, ascending=True)
        + 0.20 * _rank_pct(-turn, ascending=True)
        + 0.15 * _rank_pct(-ret20, ascending=True)
    )

    if engine == "static9_invvol_ir":
        return static9_score
    if engine == "ind_roe_2d":
        return ind_roe_2d
    # eq_blend: deterministic 50/50 blend of static9_invvol_ir and ind_roe_2d
    return 0.50 * _zscore(static9_score) + 0.50 * _zscore(ind_roe_2d)


def select_buffered_sqrtcap_weights(
    frame: pd.DataFrame,
    scores: pd.Series,
    *,
    previous_weights: Mapping[str, float] | None = None,
    top_n: int = 30,
    exit_rank: int = 80,
    max_single_weight: float = 0.06,
    max_industry_weight: float = 0.20,
    max_monthly_turnover: float = 0.25,
) -> pd.Series:
    """Apply Top30/Exit80 rank buffer, SqrtCap weighting, caps, and one-way turnover cap."""
    work = frame.copy()
    work["_score"] = pd.to_numeric(scores, errors="coerce")
    work = work.dropna(subset=["_score"]).sort_values(["_score", "stock_code"], ascending=[False, True])
    if work.empty:
        return pd.Series(dtype=float)

    work["_rank"] = np.arange(1, len(work) + 1, dtype=int)
    prev = {str(k): float(v) for k, v in (previous_weights or {}).items() if float(v) > 0.0}
    held_codes = set(prev)

    ind_series = (
        work["industry"].astype("string").fillna("UNKNOWN").str.strip().replace("", "UNKNOWN")
        if "industry" in work.columns
        else pd.Series("UNKNOWN", index=work.index, dtype="string")
    )
    work["_ind"] = ind_series

    kept = work[work["stock_code"].astype(str).isin(held_codes) & (work["_rank"] <= exit_rank)]
    picked_codes = list(kept["stock_code"].astype(str).head(top_n))
    picked_set = set(picked_codes)
    for code in work["stock_code"].astype(str):
        if len(picked_codes) >= top_n:
            break
        if code not in picked_set:
            picked_codes.append(code)
            picked_set.add(code)

    sub = work[work["stock_code"].astype(str).isin(picked_set)].copy()
    mv = pd.to_numeric(sub.get("circ_mv_cny", pd.Series(1.0, index=sub.index)), errors="coerce").fillna(1.0).clip(lower=1.0)
    raw_w = pd.Series(np.sqrt(mv.to_numpy(dtype=float)), index=sub["stock_code"].astype(str))
    ind_map = pd.Series(sub["_ind"].to_numpy(), index=sub["stock_code"].astype(str))
    target_w = _apply_caps_deterministic(
        raw_w,
        ind_map,
        max_single_weight=max_single_weight,
        max_industry_weight=max_industry_weight,
    )

    if prev and max_monthly_turnover > 0.0:
        all_codes = sorted(set(prev) | set(target_w.index))
        p_vec = np.array([prev.get(c, 0.0) for c in all_codes], dtype=float)
        t_vec = np.array([float(target_w.get(c, 0.0)) for c in all_codes], dtype=float)
        one_way = 0.5 * float(np.abs(t_vec - p_vec).sum())
        if one_way > max_monthly_turnover and one_way > 1e-12:
            blend = max_monthly_turnover / one_way
            blended = p_vec + blend * (t_vec - p_vec)
            s = float(blended.sum())
            if s > 1e-12:
                blended /= s
            target_w = pd.Series(blended, index=all_codes, dtype=float)
            target_w = target_w[target_w > 1e-9]

    return target_w.sort_index()


def build_alpha_governor_fortress_v8_lite(
    *,
    start: str,
    end: str,
    data_provider: Any,
    engine: str = "eq_blend",
    min_amount_cny: float = 30_000_000.0,
    top_n: int = 30,
    exit_rank: int = 80,
    max_single_weight: float = 0.06,
    max_industry_weight: float = 0.20,
    max_monthly_turnover: float = 0.25,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """SAA StrategyBuilder entrypoint for ``alpha_governor_fortress_v8_lite``."""
    if engine not in SUPPORTED_ENGINES:
        raise ValueError(f"unsupported engine={engine!r}; expected one of {sorted(SUPPORTED_ENGINES)}")

    req = DataRequest.build(start=start, end=end)
    prices = data_provider.read("stock_daily", req)
    if prices is None or prices.empty:
        return pd.DataFrame(), pd.DataFrame()

    px = prices.copy()
    px["trade_date"] = pd.to_datetime(px["trade_date"], errors="coerce").dt.normalize()
    px["stock_code"] = px["stock_code"].astype(str)
    px = px.sort_values(["stock_code", "trade_date"]).drop_duplicates(["stock_code", "trade_date"], keep="last")
    px["close"] = pd.to_numeric(px["close"], errors="coerce")
    amt_col = "amount_cny" if "amount_cny" in px.columns else "amount"
    px["amount_cny"] = pd.to_numeric(px.get(amt_col, np.nan), errors="coerce")
    px["adv20_cny"] = px.groupby("stock_code")["amount_cny"].transform(lambda s: s.rolling(20, min_periods=5).mean())
    px["ret1"] = px.groupby("stock_code")["close"].pct_change()
    px["ret20"] = px.groupby("stock_code")["close"].pct_change(20)
    px["vol20"] = px.groupby("stock_code")["ret1"].transform(lambda s: s.rolling(20, min_periods=10).std(ddof=1))

    try:
        basic = data_provider.read("daily_basic", req)
    except Exception:
        basic = pd.DataFrame()
    if basic is not None and not basic.empty:
        db = basic.copy()
        db["trade_date"] = pd.to_datetime(db["trade_date"], errors="coerce").dt.normalize()
        db["stock_code"] = db["stock_code"].astype(str)
        keep_cols = [c for c in ("stock_code", "trade_date", "pe_ttm", "pb", "dv_ttm", "circ_mv_cny", "turnover_rate_f_pct", "turnover_rate", "roe_ttm") if c in db.columns]
        db = db[keep_cols].drop_duplicates(["stock_code", "trade_date"], keep="last")
        px = px.merge(db, on=["stock_code", "trade_date"], how="left")

    from .factor_utils import filter_tradable_pit
    px = filter_tradable_pit(px, data_provider, start, end)
    if px.empty:
        return pd.DataFrame(), pd.DataFrame()
    dates = sorted(px["trade_date"].dropna().unique())
    date_series = pd.Series(pd.to_datetime(dates))
    rebal_dates = list(date_series.groupby(date_series.dt.to_period("M")).first().tolist())
    prev_w: dict[str, float] = {}
    rows: list[dict[str, object]] = []

    for dt in rebal_dates:
        day = px[px["trade_date"].eq(dt) & px["adv20_cny"].ge(min_amount_cny).fillna(False)].copy()
        if day.empty:
            continue
        scores = score_fortress_cross_section(day, engine=engine)
        weights = select_buffered_sqrtcap_weights(
            day,
            scores,
            previous_weights=prev_w,
            top_n=top_n,
            exit_rank=exit_rank,
            max_single_weight=max_single_weight,
            max_industry_weight=max_industry_weight,
            max_monthly_turnover=max_monthly_turnover,
        )
        if weights.empty:
            continue
        prev_w = {str(k): float(v) for k, v in weights.items()}
        for code, w in weights.items():
            rows.append({
                "signal_date": pd.Timestamp(dt),
                "stock_code": str(code),
                "target_weight": float(w),
                "score": float(scores.loc[day["stock_code"].eq(code)].iloc[0]) if day["stock_code"].eq(code).any() else 0.0,
                "side": "long",
            })

    if not rows:
        return pd.DataFrame(), pd.DataFrame()

    sig_df = pd.DataFrame(rows)
    sig_df["trade_date"] = pd.to_datetime(sig_df["signal_date"])
    signals, obs = emit_signals(
        sig_df[["trade_date", "stock_code", "score"]],
        strategy_id=STRATEGY_ID,
        version=STRATEGY_VERSION,
        hold_days=HOLD_DAYS,
        signal_type="window",
        source_artifact=f"{STRATEGY_ID}:{engine}",
        defect_tags="static_st",
        beta_tag="zz800_all_a_liquid",
        alpha_tag=f"ag_v8_{engine}",
        provider=data_provider,
        datasets=["stock_daily", "daily_basic"],
    )
    if not signals.empty:
        # Preserve exact SqrtCap + capped target weights
        w_map = sig_df.set_index(["signal_date", "stock_code"])["target_weight"]
        idx = pd.MultiIndex.from_arrays([pd.to_datetime(signals["signal_date"]), signals["stock_code"].astype(str)])
        signals = signals.copy()
        signals["target_weight"] = w_map.reindex(idx).to_numpy()
    return signals, obs
