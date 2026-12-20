"""Rank-buffered CSI300 pure-equity defensive sleeves for v0.1.40.

Adds strictly causal 2.5x rank-buffer retention (Top 20 entry / Top 50 exit)
to the verified CSI300 complement sleeves from ``jq_more.py`` without altering
any existing v0.1.38.2 / v0.1.39 strategies or profiles.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .jq_more import (
    HOLD_DAYS as HOLD_DAYS,
    _betas,
    _emit,
    _fina,
    _latest_fina,
    _load,
    _market,
    _members,
    _month_dates,
    _slice,
    _wide,
)
from .strategy_utils import assign_capped_weights, select_with_rank_buffer

CASH_CSI_BUF_ID = "csi300_cash_earnings_yield_buf_v1"
LOW_BETA_BUF_ID = "csi300_low_beta_buf_v1"
LOW_SKEW_BUF_ID = "csi300_low_skew_buf_v1"

DEFAULT_TOP_N = 20
DEFAULT_EXIT_RANK = 50
DEFAULT_MIN_NAMES = 5


def _buffered_select(
    scored_panel: pd.DataFrame,
    *,
    top_n: int,
    exit_rank: int,
    min_names: int,
) -> pd.DataFrame:
    if scored_panel.empty:
        return pd.DataFrame()
    clean = scored_panel.replace([np.inf, -np.inf], np.nan).dropna(subset=["score"]).copy()
    if clean.empty:
        return pd.DataFrame()
    counts = clean.groupby("trade_date")["stock_code"].transform("count")
    clean = clean.loc[counts.ge(min_names)].copy()
    if clean.empty:
        return pd.DataFrame()
    picked = select_with_rank_buffer(
        clean[["trade_date", "stock_code", "score"]],
        top_n=top_n,
        exit_rank=max(top_n, exit_rank),
        score_col="score",
    )
    if picked.empty:
        return pd.DataFrame()
    return picked.reset_index(drop=True)

def _apply_optional_weights(
    selected: pd.DataFrame,
    panel: pd.DataFrame,
    *,
    weighting_mode: str,
    max_single_weight: float,
    max_industry_weight: float,
) -> pd.DataFrame:
    if selected.empty or weighting_mode == "equal":
        return selected
    meta_cols = [c for c in ("circ_mv_cny", "industry_l2") if c in panel.columns]
    if not meta_cols:
        return selected
    meta = panel[["trade_date", "stock_code", *meta_cols]].drop_duplicates(["trade_date", "stock_code"])
    merged = selected.merge(meta, on=["trade_date", "stock_code"], how="left")
    parts: list[pd.DataFrame] = []
    for _, grp in merged.groupby("trade_date", sort=True):
        day = grp.copy()
        day["target_weight"] = assign_capped_weights(
            day,
            mode=weighting_mode,
            mv_col="circ_mv_cny",
            industry_col="industry_l2",
            max_single_weight=max_single_weight,
            max_industry_weight=max_industry_weight,
        )
        parts.append(day)
    return pd.concat(parts, ignore_index=True) if parts else selected



def _cash_scored_panel(panel: pd.DataFrame, fina: pd.DataFrame, start: str) -> pd.DataFrame:
    parts: list[pd.DataFrame] = []
    pe_column = "pe_ttm" if "pe_ttm" in panel.columns else "pe"
    restrict_codes = set(panel["stock_code"].astype(str))
    for day in _month_dates(panel, start):
        day_rows = panel.loc[panel["trade_date"].eq(day)].drop_duplicates("stock_code")
        day_rows = day_rows.loc[day_rows["stock_code"].isin(restrict_codes)]
        latest = _latest_fina(fina, day)
        merged = day_rows.merge(
            latest[["stock_code", "roe_waa", "ocf_to_profit"]],
            on="stock_code",
            how="inner",
        )
        pe = pd.to_numeric(merged[pe_column], errors="coerce")
        merged = merged.loc[
            merged["roe_waa"].gt(0) & merged["ocf_to_profit"].gt(0) & pe.gt(0)
        ].copy()
        if merged.empty:
            continue
        merged["score"] = merged["ocf_to_profit"] / pe.loc[merged.index]
        parts.append(
            pd.DataFrame(
                {
                    "trade_date": day,
                    "stock_code": merged["stock_code"].astype(str).to_numpy(),
                    "score": merged["score"].to_numpy(dtype=float),
                }
            )
        )
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


def _risk_scored_panel(panel: pd.DataFrame, start: str, *, kind: str) -> pd.DataFrame:
    if panel.empty:
        return pd.DataFrame()
    if "circ_mv_cny" not in panel.columns:
        raise ValueError("circ_mv_cny is required")
    close = _wide(panel, "close")
    circ = _wide(panel, "circ_mv_cny")
    parts: list[pd.DataFrame] = []
    for day in _month_dates(panel, start):
        codes = [code for code in _members(panel, day) if code in close.columns]
        if len(codes) < DEFAULT_MIN_NAMES or day not in close.index:
            continue
        history = _slice(close[codes], day, 121)
        if len(history) < 80:
            continue
        returns = history.pct_change(fill_method=None).iloc[1:]
        caps = circ.loc[day].reindex(codes) if day in circ.index else pd.Series(dtype=float)
        market = _market(returns, caps)
        if kind == "beta":
            scores = -_betas(returns, market)
        elif kind == "skew":
            scores = -returns.iloc[-60:].skew()
        else:
            raise ValueError(kind)
        scores = scores.replace([np.inf, -np.inf], np.nan).dropna()
        if scores.empty:
            continue
        parts.append(
            pd.DataFrame(
                {
                    "trade_date": day,
                    "stock_code": scores.index.astype(str),
                    "score": scores.to_numpy(dtype=float),
                }
            )
        )
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


def build_csi300_cash_earnings_yield_buf(
    root,
    start,
    end=None,
    *,
    data_provider,
    top_n: int = DEFAULT_TOP_N,
    exit_rank: int = DEFAULT_EXIT_RANK,
    min_names: int = DEFAULT_MIN_NAMES,
    weighting_mode: str = "equal",
    max_single_weight: float = 0.06,
    max_industry_weight: float = 0.20,
    **kwargs,
):
    del root, kwargs
    panel, _history, _request = _load(data_provider, start, end, pool="csi300", lookback=40, with_sw=(weighting_mode != "equal"))
    if panel.empty:
        return _emit(panel, data_provider, CASH_CSI_BUF_ID, ["stock_daily"], "static_st", "cash_earnings_yield_buf", "csi300")
    scored = _cash_scored_panel(panel, _fina(data_provider, end), start)
    selected = _buffered_select(scored, top_n=top_n, exit_rank=exit_rank, min_names=min_names)
    selected = _apply_optional_weights(
        selected, panel, weighting_mode=weighting_mode,
        max_single_weight=max_single_weight, max_industry_weight=max_industry_weight,
    )
    signals, daily = _emit(
        selected,
        data_provider,
        CASH_CSI_BUF_ID,
        ["stock_daily", "daily_basic", "fina_indicator", "universe_csi300_pit", "stock_basic"],
        "static_st",
        "cash_earnings_yield_buf",
        "csi300",
    )
    if weighting_mode != "equal" and not signals.empty and "target_weight" in selected.columns:
        wmap = selected.set_index(["trade_date", "stock_code"])["target_weight"]
        signals["target_weight"] = [
            float(wmap.get((pd.Timestamp(d), str(c)), w))
            for d, c, w in zip(signals["signal_date"], signals["stock_code"], signals["target_weight"])
        ]
    if not signals.empty:
        signals["tranche_divisor"] = 1
    return signals, daily


def build_csi300_low_beta_buf(
    root,
    start,
    end=None,
    *,
    data_provider,
    top_n: int = DEFAULT_TOP_N,
    exit_rank: int = DEFAULT_EXIT_RANK,
    min_names: int = DEFAULT_MIN_NAMES,
    weighting_mode: str = "equal",
    max_single_weight: float = 0.06,
    max_industry_weight: float = 0.20,
    **kwargs,
):
    del root, kwargs
    panel, _history, _request = _load(data_provider, start, end, pool="csi300", lookback=280, with_sw=(weighting_mode != "equal"))
    if panel.empty:
        return _emit(panel, data_provider, LOW_BETA_BUF_ID, ["stock_daily"], "static_st", "low_beta_buf", "csi300")
    scored = _risk_scored_panel(panel, start, kind="beta")
    selected = _buffered_select(scored, top_n=top_n, exit_rank=exit_rank, min_names=min_names)
    selected = _apply_optional_weights(
        selected, panel, weighting_mode=weighting_mode,
        max_single_weight=max_single_weight, max_industry_weight=max_industry_weight,
    )
    signals, daily = _emit(
        selected,
        data_provider,
        LOW_BETA_BUF_ID,
        ["stock_daily", "daily_basic", "universe_csi300_pit", "stock_basic"],
        "static_st",
        "low_beta_buf",
        "csi300",
    )
    if weighting_mode != "equal" and not signals.empty and "target_weight" in selected.columns:
        wmap = selected.set_index(["trade_date", "stock_code"])["target_weight"]
        signals["target_weight"] = [
            float(wmap.get((pd.Timestamp(d), str(c)), w))
            for d, c, w in zip(signals["signal_date"], signals["stock_code"], signals["target_weight"])
        ]
    if not signals.empty:
        signals["tranche_divisor"] = 1
    return signals, daily


def build_csi300_low_skew_buf(
    root,
    start,
    end=None,
    *,
    data_provider,
    top_n: int = DEFAULT_TOP_N,
    exit_rank: int = DEFAULT_EXIT_RANK,
    min_names: int = DEFAULT_MIN_NAMES,
    **kwargs,
):
    del root, kwargs
    panel, _history, _request = _load(data_provider, start, end, pool="csi300", lookback=280, with_sw=False)
    if panel.empty:
        return _emit(panel, data_provider, LOW_SKEW_BUF_ID, ["stock_daily"], "static_st", "low_skew_buf", "csi300")
    scored = _risk_scored_panel(panel, start, kind="skew")
    selected = _buffered_select(scored, top_n=top_n, exit_rank=exit_rank, min_names=min_names)
    signals, daily = _emit(
        selected,
        data_provider,
        LOW_SKEW_BUF_ID,
        ["stock_daily", "daily_basic", "universe_csi300_pit", "stock_basic"],
        "static_st",
        "low_skew_buf",
        "csi300",
    )
    if not signals.empty:
        signals["tranche_divisor"] = 1
    return signals, daily


SPECS = (
    (CASH_CSI_BUF_ID, build_csi300_cash_earnings_yield_buf, "csi300_cash_yield_buf"),
    (LOW_BETA_BUF_ID, build_csi300_low_beta_buf, "csi300_low_beta_buf"),
    (LOW_SKEW_BUF_ID, build_csi300_low_skew_buf, "csi300_low_skew_buf"),
)
