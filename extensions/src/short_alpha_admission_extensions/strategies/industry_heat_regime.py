from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.data import require_unique, zscore
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals

from .factor_utils import attach_complete_industry, merge_required_features
from .strategy_utils import calendar_lookback_date, industry_market_gate
from .tradable_universe import attach_pit_st_flags

STRATEGY_ID = "industry_heat"
STRATEGY_VERSION = "tradable_diffusion_v1r1"
HOLD_DAYS = 3
TOP_INDUSTRIES = 5
TOP_NAMES = 10
TURNOVER_QUANTILE = 0.7
SIGNAL_MIN_AMOUNT_CNY = 20_000_000.0


def build_industry_heat_regime(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_industries: int = TOP_INDUSTRIES,
    top_names: int = TOP_NAMES,
    *,
    data_provider: MarketDataProvider,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the fixed, tradability-first Industry Heat window candidate.

    Industry heat regime helper (distinct from ``industry_heat_enhanced`` composite market gate).

    The beta layer keeps the established hot-industry gate.  The alpha layer
    removes locked limit-up names and ranks liquid low-turnover strength.  A
    market trend/PCR gate limits activation to an observable risk-on window.
    All inputs are known at T close; execution and D3 accounting are external.
    """
    codes, universe_history = load_universe(data_provider, pool, start, end)
    requested_start = pd.Timestamp(start)
    # Twenty trading sessions are sufficient for the longest stock-level
    # feature here (amount_rel20); the benchmark/PCR gate loads its own longer
    # history.  Avoid demanding unrelated limit files for a 90-day stock
    # warmup that never enters the signal formula.
    lookback_start = calendar_lookback_date(start, 45)
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).copy()
    grouped = panel.groupby("stock_code", group_keys=False)
    panel["ret_5d"] = grouped["close"].pct_change(5)
    panel["amount_rel20"] = panel["amount_cny"] / grouped["amount_cny"].transform(
        lambda s: s.rolling(20, min_periods=5).mean()
    ).replace(0, np.nan)

    basic = data_provider.read("daily_basic", request)
    valid_turnover_keys = basic.loc[
        pd.to_numeric(basic.get("turnover_rate_f_pct"), errors="coerce").notna(),
        ["stock_code", "trade_date"],
    ].drop_duplicates()
    turnover_coverage = panel[["stock_code", "trade_date"]].merge(
        valid_turnover_keys.assign(_turnover_evidenced=True),
        on=["stock_code", "trade_date"], how="left", validate="one_to_one",
    )
    turnover_exclusions = (
        turnover_coverage.assign(
            excluded_missing_turnover=turnover_coverage["_turnover_evidenced"].isna().astype(int),
        )
        .groupby("trade_date", as_index=False)["excluded_missing_turnover"].sum()
    )
    panel = merge_required_features(
        panel, basic, ["turnover_rate_f_pct"], dataset_id="daily_basic",
        coverage="available",
    )
    panel["turnover_reverse"] = -pd.to_numeric(panel["turnover_rate_f_pct"], errors="coerce")

    ind = data_provider.read("industry_pit", request)
    panel = attach_complete_industry(panel, ind)

    limits = data_provider.read("stk_limit", request)
    required_limits = {"stock_code", "trade_date", "up_limit", "down_limit"}
    if limits.empty or not required_limits.issubset(limits.columns):
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.merge(
        limits[["stock_code", "trade_date", "up_limit", "down_limit"]], on=["stock_code", "trade_date"],
        how="left", validate="one_to_one",
    ).dropna(subset=["up_limit", "down_limit"])
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel["is_limit_up"] = panel["up_limit"].notna() & panel["close"].ge(panel["up_limit"] * 0.999)
    panel["is_limit_down"] = panel["down_limit"].notna() & panel["close"].le(panel["down_limit"] * 1.001)
    panel["limit_proximity"] = panel["close"] / panel["up_limit"].replace(0, np.nan)
    panel["close_to_high"] = panel["close"] / panel["high"].replace(0, np.nan)
    panel = attach_pit_st_flags(
        panel, data_provider, DataRequest.build(start=lookback_start, end=end, stock_codes=codes),
    )
    panel = require_unique(panel, ["stock_code", "trade_date"], "tradable_diffusion panel")

    industry_daily = panel.groupby(["trade_date", "industry_l2"], dropna=False).agg(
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
    ).reset_index().sort_values("trade_date")
    market["limit_breadth"] = (market["limit_up_count"] - market["limit_down_count"]) / market["n_stocks"].replace(0, np.nan)
    market["limit_expansion"] = market["limit_up_count"].diff()
    market["limit_hot"] = market["limit_breadth"].gt(0) & market["limit_expansion"].gt(0)
    panel = panel.merge(
        market[["trade_date", "limit_hot", "limit_breadth", "limit_expansion"]],
        on="trade_date", how="left", validate="many_to_one",
    )
    panel = panel.merge(
        industry_market_gate(data_provider, start, end),
        on="trade_date", how="left", validate="many_to_one",
    )
    panel["tradable_diffusion"] = (
        panel["limit_hot"].fillna(False)
        & panel["market_trend_recovery"].astype("boolean").fillna(False).astype(bool)
        & panel["pcr_z20"].lt(0)
    )

    top = industry_daily[industry_daily["ind_n_stocks"].ge(5)].copy()
    top["industry_rank"] = top.groupby("trade_date")["beta_mom5"].rank(ascending=False, method="first")
    panel = panel.merge(
        top.loc[top["industry_rank"].le(top_industries), ["trade_date", "industry_l2"]].assign(in_top_industry=True),
        on=["trade_date", "industry_l2"], how="left", validate="many_to_one",
    )
    turnover_threshold = panel.groupby("trade_date")["turnover_reverse"].transform(
        lambda s: s.quantile(TURNOVER_QUANTILE)
    )
    board_blocked = panel["stock_code"].astype(str).str.startswith(("sh.688", "sh.900", "sz.200"))
    candidate_mask = (
        panel["tradable_diffusion"].fillna(False)
        & panel["in_top_industry"].astype("boolean").fillna(False).astype(bool)
        & panel["is_limit_up"].eq(False)
        & panel["is_limit_down"].eq(False)
        & panel["is_st_pit"].eq(False)
        & panel["turnover_reverse"].ge(turnover_threshold)
        & panel["turnover_reverse"].notna()
        & panel["amount_cny"].ge(SIGNAL_MIN_AMOUNT_CNY)
        & ~board_blocked
        & panel["trade_date"].ge(requested_start)
    )
    candidates = panel[candidate_mask].copy()
    diagnostics = panel.loc[panel["trade_date"].ge(requested_start)].groupby("trade_date").agg(
        limit_hot=("limit_hot", "first"),
        market_trend_recovery=("market_trend_recovery", "first"),
        pcr_z20=("pcr_z20", "first"),
        market_ret_20=("market_ret_20", "first"),
        market_ret_5=("market_ret_5", "first"),
        market_ret_20_change_5=("market_ret_20_change_5", "first"),
        market_ma_10=("market_ma_10", "first"),
        n_universe=("stock_code", "nunique"),
        n_top_industry=("in_top_industry", lambda values: int(values.astype("boolean").fillna(False).astype(bool).sum())),
    ).reset_index()
    diagnostics = diagnostics.merge(
        turnover_exclusions, on="trade_date", how="left", validate="one_to_one",
    )
    diagnostics["excluded_missing_turnover"] = (
        diagnostics["excluded_missing_turnover"].fillna(0).astype(int)
    )
    candidate_counts = candidates.groupby("trade_date")["stock_code"].nunique()
    diagnostics["n_candidates"] = diagnostics["trade_date"].map(candidate_counts).fillna(0).astype(int)
    diagnostics["gate_limit_hot"] = diagnostics["limit_hot"].fillna(False)
    diagnostics["gate_trend_recovery"] = diagnostics["market_trend_recovery"].astype("boolean").fillna(False).astype(bool)
    diagnostics["gate_pcr_below_mean"] = diagnostics["pcr_z20"].lt(0)
    diagnostics["gate_open"] = (
        diagnostics["gate_limit_hot"]
        & diagnostics["gate_trend_recovery"]
        & diagnostics["gate_pcr_below_mean"]
    )
    diagnostics["strategy_id"] = STRATEGY_ID
    diagnostics["strategy_version"] = STRATEGY_VERSION
    diagnostics["source_quality"] = "import_validated"
    diagnostics["alpha_mode"] = "nonlimit_low_turn_pcr_window"
    if candidates.empty:
        return pd.DataFrame(), diagnostics
    candidates["score"] = (
        candidates["turnover_reverse"].fillna(0)
        + candidates["limit_proximity"].fillna(0)
        + candidates["close_to_high"].fillna(0)
        + candidates["beta_mom5"].fillna(0) * 0.25
    )
    selected = candidates.sort_values(
        ["trade_date", "score", "amount_cny"], ascending=[True, False, False]
    ).groupby("trade_date", group_keys=False).head(top_names).copy()
    selected["rank"] = selected.groupby("trade_date").cumcount() + 1
    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    # Preserve cash when fewer than the configured ten executable names exist;
    # this also enforces the Card's 10% single-name sleeve cap.
    selected["target_weight"] = 1.0 / float(top_names)
    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "daily_basic", "industry_pit", "stk_limit", "benchmark_csi1000", "option_pcr"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        STRATEGY_ID, STRATEGY_VERSION, HOLD_DAYS, "window", "import_validated",
        "raw_tradable_diffusion_beta_alpha", entry_model="next_vwap",
    )
    signals["beta_tag"] = "beta_mom5+limit_hot+trend_recovery+pcr_low"
    signals["alpha_tag"] = "nonlimit+low_daily_turnover_rate_f+close_strength"
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = "capacity_small;sparse_window;pit_industry_dependency;pcr_dependency"
    selected_observations = selected.groupby("trade_date").agg(
        n_names=("stock_code", "nunique"),
        n_industries=("industry_l2", "nunique"),
        avg_amount_cny=("amount_cny", "mean"),
        avg_beta_mom5=("beta_mom5", "mean"),
        avg_amount_rel20=("amount_rel20", "mean"),
        market_ret_20=("market_ret_20", "first"),
        market_ret_5=("market_ret_5", "first"),
        market_ret_20_change_5=("market_ret_20_change_5", "first"),
        market_ma_10=("market_ma_10", "first"),
        market_trend_recovery=("market_trend_recovery", "first"),
        pcr_z20=("pcr_z20", "first"),
    ).reset_index()
    observations = diagnostics.merge(
        selected_observations[["trade_date", "n_names", "n_industries", "avg_amount_cny", "avg_beta_mom5", "avg_amount_rel20"]],
        on="trade_date", how="left", validate="one_to_one",
    )
    observations["n_names"] = observations["n_names"].fillna(0).astype(int)
    observations["n_industries"] = observations["n_industries"].fillna(0).astype(int)
    return signals, observations
