"""Industry intraday-momentum plus overnight-reversal sleeve.

The 15-session industry score on date T uses that day's open and close.
It is not shifted back a session. Signals are emitted on the first trading
day of each month. This module does not call the industry-composite builder.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from .jq_complement_common import (
    emit_signals,
    load_price_panel,
    rebalance_dates,
    signal_window,
    universe_codes,
    apply_pool,
    with_industry,
)

STRATEGY_ID = "industry_session_split_v1"
STRATEGY_VERSION = "v1"
HOLD_DAYS = 20
WINDOW = 15
TOP_FRACTION = 0.20
NAMES_PER_INDUSTRY = 2
MAX_NAMES = 30


def build_industry_session_split(
    root: Path,
    start: str,
    end: str | None,
    *,
    data_provider: object,
    pool: str = "csi1000",
    window: int = WINDOW,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    del root, kwargs
    codes, history = universe_codes(data_provider, pool, start, end)
    panel, request = load_price_panel(
        data_provider, start, end, stock_codes=codes, lookback_days=120, require_basics=False,
    )
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = apply_pool(panel, history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = with_industry(panel, data_provider, request)
    panel = panel.loc[panel["industry_l2"].astype(str).ne("UNKNOWN")].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    panel["intraday"] = pd.to_numeric(panel["close"], errors="coerce") / pd.to_numeric(panel["open"], errors="coerce") - 1.0
    previous_close = panel.groupby("stock_code")["close"].shift(1)
    panel["overnight"] = pd.to_numeric(panel["open"], errors="coerce") / previous_close - 1.0
    industry = (
        panel.groupby(["trade_date", "industry_l2"], as_index=False)
        .agg(intraday=("intraday", "mean"), overnight=("overnight", "mean"))
        .sort_values(["industry_l2", "trade_date"])
    )
    industry["m0"] = industry.groupby("industry_l2")["intraday"].transform(
        lambda series: series.rolling(window, min_periods=window).sum(),
    )
    industry["m1"] = industry.groupby("industry_l2")["overnight"].transform(
        lambda series: series.rolling(window, min_periods=window).sum(),
    )
    industry = industry.dropna(subset=["m0", "m1"])
    if industry.empty:
        return pd.DataFrame(), pd.DataFrame()
    # High intraday momentum scores high. Low overnight return scores high.
    industry["score_m0"] = industry.groupby("trade_date")["m0"].rank(ascending=True, method="average")
    industry["score_m1"] = industry.groupby("trade_date")["m1"].rank(ascending=False, method="average")
    industry["score"] = industry["score_m0"] + industry["score_m1"]
    industry["industry_count"] = industry.groupby("trade_date")["industry_l2"].transform("nunique")
    industry["keep_n"] = np.maximum(1, np.floor(industry["industry_count"] * TOP_FRACTION)).astype(int)
    industry["industry_rank"] = industry.groupby("trade_date")["score"].rank(ascending=False, method="first")
    chosen = industry.loc[industry["industry_rank"].le(industry["keep_n"]), ["trade_date", "industry_l2", "score"]]

    amount_column = "amount_cny" if "amount_cny" in panel.columns else "volume_shares"
    names = panel.merge(chosen, on=["trade_date", "industry_l2"], how="inner")
    names["liquidity"] = pd.to_numeric(names[amount_column], errors="coerce")
    names["name_rank"] = names.groupby(["trade_date", "industry_l2"])["liquidity"].rank(
        ascending=False, method="first",
    )
    names = names.loc[names["name_rank"].le(NAMES_PER_INDUSTRY)].copy()
    names["industry_pick"] = names.groupby("trade_date")["score"].rank(ascending=False, method="first")
    names = names.sort_values(["trade_date", "industry_pick", "name_rank", "stock_code"])
    names = names.groupby("trade_date", group_keys=False).head(MAX_NAMES)
    names = signal_window(names, start)
    names = names.loc[rebalance_dates(names["trade_date"], "monthly")].copy()
    if names.empty:
        return pd.DataFrame(), pd.DataFrame()
    return emit_signals(
        names,
        strategy_id=STRATEGY_ID,
        version=STRATEGY_VERSION,
        hold_days=HOLD_DAYS,
        signal_type="window",
        source_artifact="local_tushare:industry_session_split",
        defect_tags="sw_l2_not_l1;equal_weight_industry;session_split_not_composite;unclassified_sw_dropped;external_unverified",
        beta_tag="industry_session_split",
        alpha_tag="intraday_momentum_overnight_reversal",
        provider=data_provider,
        datasets=["stock_daily", "industry_pit"],
    )
