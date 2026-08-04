from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.data import amount_to_cny, daily_basic, industry, limit_panel, require_unique, static_st_flags, stock_panel, universe, zscore
from short_alpha_admission.schema import normalise_signals


STRATEGY_ID = "industry_heat"
STRATEGY_VERSION = "focused_d3_v2"
HOLD_DAYS = 3
TOP_INDUSTRIES = 5
TOP_NAMES = 30


def build_industry_heat(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_industries: int = TOP_INDUSTRIES,
    top_names: int = TOP_NAMES,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Rebuild the established focused D3 beta_mom5/limit_hot/low-turn rule.

    Every feature is known at T close.  No future-return column is created in
    this module; T+1 entry, D3 exit, costs, and fills belong to shared layers.
    """
    codes = universe(root, pool)
    panel = stock_panel(root, codes, start, end)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).copy()
    grouped = panel.groupby("stock_code", group_keys=False)
    panel["ret_1d"] = grouped["close"].pct_change()
    panel["ret_5d"] = grouped["close"].pct_change(5)
    panel["amount_cny"] = amount_to_cny(panel)
    panel["amount_rel20"] = panel["amount_cny"] / grouped["amount_cny"].transform(
        lambda s: s.rolling(20, min_periods=5).mean()
    ).replace(0, np.nan)
    basic = daily_basic(root, codes)
    if basic.empty or "turnover_rate_f" not in basic.columns:
        raise RuntimeError("industry_heat requires daily turnover_rate_f for the focused formula")
    panel = panel.merge(
        basic[["stock_code", "trade_date", "turnover_rate_f"]],
        on=["stock_code", "trade_date"], how="left", validate="one_to_one",
    )
    panel["turnover_reverse"] = -pd.to_numeric(panel["turnover_rate_f"], errors="coerce")

    ind = industry(root)
    if ind.empty:
        raise RuntimeError("industry_heat requires an industry map")
    panel = panel.merge(ind[["stock_code", "industry_l2"]], on="stock_code", how="left", validate="many_to_one")
    panel["industry_l2"] = panel["industry_l2"].fillna("UNKNOWN")
    limits = limit_panel(root, codes)
    if limits.empty:
        raise RuntimeError("industry_heat requires stk_limit")
    panel = panel.merge(
        limits[["stock_code", "trade_date", "up_limit", "down_limit"]],
        on=["stock_code", "trade_date"], how="left", validate="one_to_one",
    )
    panel["is_limit_up"] = panel["up_limit"].notna() & panel["close"].ge(panel["up_limit"] * 0.999)
    panel["is_limit_down"] = panel["down_limit"].notna() & panel["close"].le(panel["down_limit"] * 1.001)
    panel["limit_proximity"] = panel["close"] / panel["up_limit"].replace(0, np.nan)
    panel["close_to_high"] = panel["close"] / panel["high"].replace(0, np.nan)
    panel = panel.merge(static_st_flags(root, codes), on="stock_code", how="left", validate="many_to_one")
    panel["is_st_static"] = panel["is_st_static"].fillna(False)
    panel = panel.drop(columns=["is_st_pit"], errors="ignore")
    panel = require_unique(panel, ["stock_code", "trade_date"], "focused industry_heat panel")

    industry_panel = panel[panel["industry_l2"].ne("UNKNOWN")].copy()
    industry_daily = industry_panel.groupby(["trade_date", "industry_l2"], dropna=False).agg(
        ind_ret_5d=("ret_5d", "mean"),
        ind_n_stocks=("stock_code", "nunique"),
        ind_limit_up_share=("is_limit_up", "mean"),
        ind_limit_down_share=("is_limit_down", "mean"),
    ).reset_index()
    industry_daily["beta_mom5"] = industry_daily.groupby("trade_date", group_keys=False)["ind_ret_5d"].transform(zscore)
    panel = panel.merge(
        industry_daily[["trade_date", "industry_l2", "ind_n_stocks", "ind_ret_5d", "beta_mom5"]],
        on=["trade_date", "industry_l2"], how="left", validate="many_to_one",
    )
    market = panel.groupby("trade_date").agg(
        limit_up_count=("is_limit_up", "sum"),
        limit_down_count=("is_limit_down", "sum"),
        n_stocks=("stock_code", "nunique"),
        market_ret_5d=("ret_5d", "mean"),
    ).reset_index().sort_values("trade_date")
    market["limit_breadth"] = (market["limit_up_count"] - market["limit_down_count"]) / market["n_stocks"].replace(0, np.nan)
    market["limit_expansion"] = market["limit_up_count"].diff()
    market["limit_hot"] = (
        market["limit_breadth"].gt(0)
        & market["limit_expansion"].gt(0)
    )
    panel = panel.merge(market[["trade_date", "limit_hot", "limit_breadth", "limit_expansion", "market_ret_5d"]], on="trade_date", how="left", validate="many_to_one")

    top = industry_daily[industry_daily["ind_n_stocks"].ge(5)].copy()
    top["industry_rank"] = top.groupby("trade_date")["beta_mom5"].rank(ascending=False, method="first")
    panel = panel.merge(
        top.loc[top["industry_rank"].le(top_industries), ["trade_date", "industry_l2"]].assign(in_top_industry=True),
        on=["trade_date", "industry_l2"], how="left", validate="many_to_one",
    )
    turnover_threshold = panel.groupby("trade_date")["turnover_reverse"].transform("median")
    candidates = panel[
        panel["limit_hot"].fillna(False)
        & panel["in_top_industry"].fillna(False)
        & panel["is_limit_up"].fillna(False)
        & panel["turnover_reverse"].ge(turnover_threshold)
        & panel["turnover_reverse"].notna()
        & panel["amount_cny"].gt(0)
        & panel["is_st_static"].eq(False)
    ].copy()
    if candidates.empty:
        return pd.DataFrame(), pd.DataFrame()
    candidates["score"] = (
        candidates["turnover_reverse"].fillna(0)
        + candidates["limit_proximity"].fillna(0)
        + candidates["close_to_high"].fillna(0)
        + candidates["beta_mom5"].fillna(0) * 0.25
    )
    selected = candidates.sort_values(["trade_date", "score", "amount_cny"], ascending=[True, False, False]).groupby(
        "trade_date", group_keys=False
    ).head(top_names).copy()
    selected["rank"] = selected.groupby("trade_date").cumcount() + 1
    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = 1.0 / selected.groupby("trade_date")["stock_code"].transform("count")
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}), STRATEGY_ID, STRATEGY_VERSION,
        HOLD_DAYS, "window", "import_validated", "raw_focused_beta_mom5_limit_hot", entry_model="next_vwap",
    )
    signals["beta_tag"] = "beta_mom5+market_limit_hot"
    signals["alpha_tag"] = "limit_up+low_daily_turnover_rate_f"
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = "capacity_small;sparse_selection;recession_failure;static_industry_map"
    observations = selected.groupby("trade_date").agg(
        n_names=("stock_code", "nunique"), n_industries=("industry_l2", "nunique"),
        avg_amount_cny=("amount_cny", "mean"), avg_beta_mom5=("beta_mom5", "mean"),
        avg_amount_rel20=("amount_rel20", "mean"),
    ).reset_index()
    observations["strategy_id"] = STRATEGY_ID
    observations["strategy_version"] = STRATEGY_VERSION
    observations["source_quality"] = "import_validated"
    return signals, observations
