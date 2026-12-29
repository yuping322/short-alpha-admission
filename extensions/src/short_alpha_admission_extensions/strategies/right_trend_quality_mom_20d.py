"""Right-side Trend Quality Momentum 20d Buffered Strategy (``right_trend_quality_mom_20d_v1``).

Fills the right-side bull-market / growth-trend offensive gap in ``live_attack_v0200_cand``:
- Strictly causal 120d skip-5d risk-adjusted momentum (``ret_120d_skip5 / vol_60d``),
- 120d breakout proximity (``close / max_120d``) with anti-chase cap (``ret_20d <= 0.35``),
- 20d up-day vs down-day volume confirmation,
- Profitability quality floor (``pe_ttm > 0`` / ``ep > 0``),
- ADV20 >= 30M CNY liquidity gate, 20-session periodic rebalance, Top25/Exit75 causal rank
  buffer, Sqrt(circ_mv) weighting (stock <= 6%, industry <= 20%), ``tranche_divisor = 1``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .review_calendar import ReviewCalendar, strict_members

from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission.market_data.contracts import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider

from .factor_utils import attach_adjusted_close
from .jq_complement_common import attach_known_at
from .strategy_utils import (
    assign_capped_weights,
    every_n_sessions_mask,
    select_with_rank_buffer,
)

STRATEGY_ID = "right_trend_quality_mom_20d_v1"
VERSION = "v1"
FAMILY = "right_trend_quality_momentum"
HOLD_DAYS = 20
DEFAULT_TOP_N = 25
DEFAULT_EXIT_RANK = 75
DEFAULT_ADV_MIN = 30_000_000.0
DEFAULT_MAX_RET20 = 0.35


def build_right_trend_quality_mom_20d(
    root: Path,
    start: str,
    end: str | None,
    *,
    data_provider: MarketDataProvider,
    pool: str = "zz800",
    top_n: int = DEFAULT_TOP_N,
    exit_rank: int = DEFAULT_EXIT_RANK,
    rebalance_sessions: int = HOLD_DAYS,
    adv_min_cny: float = DEFAULT_ADV_MIN,
    max_ret20: float = DEFAULT_MAX_RET20,
    max_single_weight: float = 0.06,
    max_industry_weight: float = 0.20,
    review_calendar: ReviewCalendar | None = None,
    **kwargs: Any,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build strictly causal right-side trend + quality momentum signals (20d periodic)."""
    del root, kwargs
    pool_norm = str(pool or "zz800").strip().lower()
    if pool_norm not in {"zz800", "all_a", "csi300", "csi500", "csi1000"}:
        raise ValueError(f"Unsupported pool for {STRATEGY_ID}: {pool!r}")
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=260)).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end)

    panel = data_provider.read("stock_daily", request)
    strict = review_calendar is not None and review_calendar.strict_replay
    if strict:
        if panel.empty:
            raise ValueError("missing stock_daily for trend replay")
        review_calendar.check_coverage(panel.trade_date, end, 125, "stock_daily")
        keep = pd.to_datetime(panel.trade_date).isin(review_calendar.required_sessions(end, 125))
        panel = panel.loc[keep].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.copy()
    panel["trade_date"] = pd.to_datetime(panel["trade_date"])
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    panel = attach_adjusted_close(panel)
    pools = ("csi300", "csi500") if pool_norm == "zz800" else (() if pool_norm == "all_a" else (pool_norm,))
    db = data_provider.read("daily_basic", request)
    if strict:
        for field in ("pe_ttm", "circ_mv_cny"):
            if db.empty or field not in db:
                raise ValueError(f"missing daily_basic.{field} for trend replay")
            review_calendar.check_coverage(db.loc[db[field].notna(), "trade_date"], end, 0, field)
    if not db.empty:
        db = db.copy()
        db["trade_date"] = pd.to_datetime(db["trade_date"])
        keep_db = [c for c in ("stock_code", "trade_date", "circ_mv_cny", "pe_ttm", "turnover_rate_f_pct") if c in db.columns]
        panel = panel.merge(db[keep_db], on=["stock_code", "trade_date"], how="left", validate="one_to_one")
    if "circ_mv_cny" not in panel.columns:
        panel["circ_mv_cny"] = 1.0
    if "pe_ttm" not in panel.columns:
        panel["pe_ttm"] = np.nan

    ind = data_provider.read("industry_pit", request)
    ind_col = "industry_l2" if "industry_l2" in ind.columns else ("industry_l1" if "industry_l1" in ind.columns else None)
    if not ind.empty and ind_col is not None:
        ind = ind.copy()
        ind["trade_date"] = pd.to_datetime(ind["trade_date"])
        panel = panel.merge(
            ind[["stock_code", "trade_date", ind_col]].rename(columns={ind_col: "industry_l2"}),
            on=["stock_code", "trade_date"],
            how="left",
            validate="one_to_one",
        )
    else:
        panel["industry_l2"] = "UNKNOWN"
    panel["industry_l2"] = panel["industry_l2"].fillna("UNKNOWN")

    g = panel.groupby("stock_code", group_keys=False)
    adj_close = pd.to_numeric(panel["adj_close"], errors="coerce")
    ret1 = pd.to_numeric(panel["adj_ret1"], errors="coerce")
    amt_col = "amount_cny" if "amount_cny" in panel.columns else ("amount" if "amount" in panel.columns else None)
    amt = pd.to_numeric(panel[amt_col], errors="coerce").fillna(0.0) if amt_col else pd.Series(0.0, index=panel.index)
    # Canonical volume_shares and legacy volume are shares. Raw Tushare vol is lots.
    field = next((k for k in ("volume_shares", "volume", "vol") if k in panel), None)
    if field is None:
        raise ValueError("missing share volume for trend confirmation")
    vol = pd.to_numeric(panel[field], errors="coerce") * (100 if field == "vol" else 1)
    vol = vol.where(np.isfinite(vol) & vol.ge(0))
    panel["volume_shares"] = vol.astype(float)
    panel = panel.drop(columns=["volume", "vol"], errors="ignore")
    panel["_trading"] = vol.gt(0) & amt.gt(0)
    if "is_suspended" in panel:
        panel["_trading"] &= panel.is_suspended.eq(False)

    panel["_amt"] = amt
    panel["adv20"] = panel.groupby("stock_code")["_amt"].transform(
        lambda s: s.rolling(20, min_periods=10).mean()
    )

    # 120d skip-5d risk-adjusted momentum (strictly causal)
    c_lag5 = g["adj_close"].shift(5)
    c_lag125 = g["adj_close"].shift(125)
    ret_120_skip5 = (c_lag5 / c_lag125.replace(0.0, np.nan)) - 1.0
    vol_60 = g["adj_ret1"].transform(
        lambda s: pd.to_numeric(s, errors="coerce").rolling(60, min_periods=30).std()
    )
    panel["f_sharpe_mom"] = ret_120_skip5 / vol_60.clip(lower=0.005)

    # 120d high breakout proximity + anti-chase 20d jump filter
    max_120 = g["adj_close"].transform(
        lambda s: pd.to_numeric(s, errors="coerce").rolling(120, min_periods=60).max()
    )
    panel["f_high_prox"] = adj_close / max_120.replace(0.0, np.nan)
    panel["ret_20d"] = (adj_close / g["adj_close"].shift(20).replace(0.0, np.nan)) - 1.0

    # 20d up-day vs down-day volume confirmation
    panel["_up_vol"] = vol.where(ret1 > 0, 0.0).where(vol.notna() & ret1.notna())
    panel["_dn_vol"] = vol.where(ret1 < 0, 0.0).where(vol.notna() & ret1.notna())
    up20 = panel.groupby("stock_code")["_up_vol"].transform(lambda s: s.rolling(20, min_periods=10).sum())
    dn20 = panel.groupby("stock_code")["_dn_vol"].transform(lambda s: s.rolling(20, min_periods=10).sum())
    panel["f_vol_confirm"] = np.log((up20 + 1.0) / (dn20 + 1.0))

    # Profitability quality floor (EP > 0)
    pe = pd.to_numeric(panel["pe_ttm"], errors="coerce")
    panel["ep"] = np.where(pe > 0, 1.0 / pe, np.nan)

    panel = panel.loc[panel["trade_date"] >= pd.Timestamp(start)].copy()
    if end is not None:
        panel = panel.loc[panel["trade_date"] <= pd.Timestamp(end)].copy()

    # Count sessions before membership/eligibility filters. Do not erase pre-entry history.
    mask = review_calendar.mask if review_calendar is not None else every_n_sessions_mask
    panel["_due"] = mask(panel["trade_date"], step=int(rebalance_sessions))
    if pools:
        histories = []
        for pool_id in pools:
            if hasattr(data_provider, "universe_history"):
                history = data_provider.universe_history(pool_id, lookback_start, end)
            else:
                history = data_provider.read(f"universe_{pool_id}_pit", request)
            histories.append(history)
        required = pd.DatetimeIndex(panel.loc[panel._due, "trade_date"].unique()).sort_values()
        panel = strict_members(panel, histories, required)
    from .factor_utils import filter_tradable_pit
    panel = filter_tradable_pit(panel.loc[panel._trading], data_provider, start, end)
    eligible_mask = (
        panel["f_vol_confirm"].notna() &
        panel["adv20"].ge(float(adv_min_cny))
        & panel["ep"].gt(0.0)
        & panel["ret_20d"].le(float(max_ret20))
        & panel["f_sharpe_mom"].notna()
        & panel["f_high_prox"].notna()
    )
    eligible = panel.loc[eligible_mask].copy()
    if eligible.empty:
        return pd.DataFrame(), pd.DataFrame()

    r1 = eligible.groupby("trade_date")["f_sharpe_mom"].rank(pct=True, ascending=True)
    r2 = eligible.groupby("trade_date")["f_high_prox"].rank(pct=True, ascending=True)
    r3 = eligible.groupby("trade_date")["f_vol_confirm"].rank(pct=True, ascending=True)
    eligible["score"] = 0.45 * r1 + 0.35 * r2 + 0.20 * r3

    rebal_mask = eligible["_due"]
    rebal_panel = eligible.loc[rebal_mask].copy()
    if rebal_panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    chosen = select_with_rank_buffer(
        rebal_panel,
        score_col="score",
        top_n=int(top_n),
        exit_rank=int(exit_rank),
    )
    if chosen.empty:
        return pd.DataFrame(), pd.DataFrame()

    weighted_parts: list[pd.DataFrame] = []
    for _, day in chosen.groupby("trade_date", sort=True):
        day = day.copy()
        day["target_weight"] = assign_capped_weights(
            day,
            mode="sqrt_circ_mv",
            mv_col="circ_mv_cny",
            industry_col="industry_l2",
            max_single_weight=float(max_single_weight),
            max_industry_weight=float(max_industry_weight),
        )
        weighted_parts.append(day)
    frame = pd.concat(weighted_parts, ignore_index=True)

    datasets = ["stock_daily", "daily_basic", "industry_pit", "stock_basic"]
    datasets.extend(f"universe_{p}_pit" for p in pools)
    frame = attach_known_at(frame, data_provider, datasets)
    frame["score_raw"] = frame["score"]
    frame["rank_pct"] = frame.groupby("trade_date")["score"].rank(pct=True, method="average")

    signals = normalise_signals(
        frame.rename(columns={"trade_date": "signal_date"}),
        STRATEGY_ID,
        VERSION,
        int(rebalance_sessions),
        "window",
        "local_contract_v1",
        STRATEGY_ID,
        entry_model="next_vwap",
    )
    signals["beta_tag"] = f"{pool_norm}_sqrtcap_right_trend"
    signals["alpha_tag"] = "right_trend_sharpe_mom_quality"
    signals["capacity_tag"] = "large"
    signals["defect_tags"] = ""
    signals["tranche_divisor"] = 1

    daily = (
        frame.groupby("trade_date")
        .agg(n_names=("stock_code", "nunique"), gross_weight=("target_weight", "sum"))
        .reset_index()
    )
    daily["strategy_id"] = STRATEGY_ID
    daily["strategy_version"] = VERSION
    daily["source_quality"] = "local_contract_v1"
    return signals, daily


__all__ = [
    "FAMILY",
    "HOLD_DAYS",
    "STRATEGY_ID",
    "VERSION",
    "build_right_trend_quality_mom_20d",
]
