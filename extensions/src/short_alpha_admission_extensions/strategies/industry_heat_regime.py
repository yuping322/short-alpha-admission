from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.data import require_unique, zscore
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission.schema import normalise_signals


STRATEGY_ID = "industry_heat"
STRATEGY_VERSION = "tradable_diffusion_v1"
HOLD_DAYS = 3
TOP_INDUSTRIES = 5
TOP_NAMES = 10
TURNOVER_QUANTILE = 0.7
SIGNAL_MIN_AMOUNT_CNY = 20_000_000.0


def _market_gate(data_provider: MarketDataProvider, start: str, end: str | None) -> pd.DataFrame:
    request = DataRequest.build(start=start, end=end)
    benchmark = data_provider.read("benchmark_csi1000", request)
    pcr = data_provider.read("option_pcr", request)
    if benchmark.empty:
        raise RuntimeError("tradable_diffusion requires CSI1000 benchmark")
    benchmark = benchmark.sort_values("trade_date").copy()
    benchmark["market_ret_20"] = benchmark["close"].pct_change(20)
    if not pcr.empty:
        pcr = pcr.sort_values("trade_date").copy()
        rolling_mean = pcr["pcr_volume"].rolling(20, min_periods=10).mean()
        rolling_std = pcr["pcr_volume"].rolling(20, min_periods=10).std(ddof=0)
        pcr["pcr_z20"] = (pcr["pcr_volume"] - rolling_mean) / rolling_std.replace(0, np.nan)
    else:
        pcr = pd.DataFrame({"trade_date": pd.array([], dtype="datetime64[ns]"), "pcr_z20": pd.array([], dtype="float64")})
    market = benchmark[["trade_date", "market_ret_20"]].merge(
        pcr[["trade_date", "pcr_z20"]], on="trade_date", how="left", validate="one_to_one"
    )
    return require_unique(market, ["trade_date"], "tradable_diffusion market gate")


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

    The beta layer keeps the established hot-industry gate.  The alpha layer
    removes locked limit-up names and ranks liquid low-turnover strength.  A
    market trend/PCR gate limits activation to an observable risk-on window.
    All inputs are known at T close; execution and D3 accounting are external.
    """
    codes = data_provider.universe(pool, as_of=end or start)
    request = DataRequest.build(start=start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).copy()
    grouped = panel.groupby("stock_code", group_keys=False)
    panel["ret_5d"] = grouped["close"].pct_change(5)
    panel["amount_rel20"] = panel["amount_cny"] / grouped["amount_cny"].transform(
        lambda s: s.rolling(20, min_periods=5).mean()
    ).replace(0, np.nan)

    basic = data_provider.read("daily_basic", request)
    if basic.empty:
        raise RuntimeError("tradable_diffusion requires daily turnover_rate_f")
    panel = panel.merge(
        basic[["stock_code", "trade_date", "turnover_rate_f_pct"]],
        on=["stock_code", "trade_date"], how="left", validate="one_to_one",
    )
    panel["turnover_reverse"] = -pd.to_numeric(panel["turnover_rate_f_pct"], errors="coerce")

    ind = data_provider.read("industry_pit", request)
    if ind.empty:
        raise RuntimeError("tradable_diffusion requires PIT industry membership")
    panel = panel.merge(
        ind[["stock_code", "trade_date", "industry_l2"]],
        on=["stock_code", "trade_date"], how="left", validate="one_to_one",
    )
    panel["industry_l2"] = panel["industry_l2"].fillna("UNKNOWN")

    limits = data_provider.read("stk_limit", request)
    if limits.empty:
        raise RuntimeError("tradable_diffusion requires stk_limit")
    panel = panel.merge(
        limits[["stock_code", "trade_date", "up_limit", "down_limit"]],
        on=["stock_code", "trade_date"], how="left", validate="one_to_one",
    )
    panel["is_limit_up"] = panel["up_limit"].notna() & panel["close"].ge(panel["up_limit"] * 0.999)
    panel["is_limit_down"] = panel["down_limit"].notna() & panel["close"].le(panel["down_limit"] * 1.001)
    panel["limit_proximity"] = panel["close"] / panel["up_limit"].replace(0, np.nan)
    panel["close_to_high"] = panel["close"] / panel["high"].replace(0, np.nan)
    # Use PIT ST flags when available; fall back to static ST snapshot
    try:
        st_pit = data_provider.read("st_flags_pit", DataRequest.build(start=start, end=end, stock_codes=codes))
        if not st_pit.empty and "is_st_pit" in st_pit.columns:
            panel = panel.merge(st_pit[["stock_code", "trade_date", "is_st_pit"]], on=["stock_code", "trade_date"], how="left", validate="one_to_one")
            panel["is_st_static"] = panel["is_st_pit"].fillna(False)
            panel = panel.drop(columns=["is_st_pit"], errors="ignore")
        else:
            raise ValueError("empty st_flags_pit, falling back to static")
    except Exception:
        basics_static = data_provider.read("stock_basic", DataRequest.build(stock_codes=codes))
        panel = panel.merge(basics_static[["stock_code", "is_st_static"]], on="stock_code", how="left", validate="many_to_one")
        panel["is_st_static"] = panel["is_st_static"].fillna(False)
    panel = require_unique(panel, ["stock_code", "trade_date"], "tradable_diffusion panel")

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
    ).reset_index().sort_values("trade_date")
    market["limit_breadth"] = (market["limit_up_count"] - market["limit_down_count"]) / market["n_stocks"].replace(0, np.nan)
    market["limit_expansion"] = market["limit_up_count"].diff()
    market["limit_hot"] = market["limit_breadth"].gt(0) & market["limit_expansion"].gt(0)
    panel = panel.merge(
        market[["trade_date", "limit_hot", "limit_breadth", "limit_expansion"]],
        on="trade_date", how="left", validate="many_to_one",
    )
    panel = panel.merge(_market_gate(data_provider, start, end), on="trade_date", how="left", validate="many_to_one")
    panel["tradable_diffusion"] = (
        panel["limit_hot"].fillna(False)
        & panel["market_ret_20"].gt(0)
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
    candidates = panel[
        panel["tradable_diffusion"].fillna(False)
        & panel["in_top_industry"].fillna(False)
        & panel["is_limit_up"].eq(False)
        & panel["is_limit_down"].eq(False)
        & panel["is_st_static"].eq(False)
        & panel["turnover_reverse"].ge(turnover_threshold)
        & panel["turnover_reverse"].notna()
        & panel["amount_cny"].ge(SIGNAL_MIN_AMOUNT_CNY)
    ].copy()
    if candidates.empty:
        return pd.DataFrame(), pd.DataFrame()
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
    selected["target_weight"] = 1.0 / selected.groupby("trade_date")["stock_code"].transform("count")
    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "daily_basic", "industry_pit", "stk_limit", "benchmark_csi1000", "option_pcr"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        STRATEGY_ID, STRATEGY_VERSION, HOLD_DAYS, "window", "import_validated",
        "raw_tradable_diffusion_beta_alpha", entry_model="next_vwap",
    )
    signals["beta_tag"] = "beta_mom5+limit_hot+r20+pcr_low"
    signals["alpha_tag"] = "nonlimit+low_daily_turnover_rate_f+close_strength"
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = "capacity_small;sparse_window;pit_industry_dependency;static_st_fallback;pcr_dependency"
    observations = selected.groupby("trade_date").agg(
        n_names=("stock_code", "nunique"),
        n_industries=("industry_l2", "nunique"),
        avg_amount_cny=("amount_cny", "mean"),
        avg_beta_mom5=("beta_mom5", "mean"),
        avg_amount_rel20=("amount_rel20", "mean"),
        market_ret_20=("market_ret_20", "first"),
        pcr_z20=("pcr_z20", "first"),
    ).reset_index()
    observations["strategy_id"] = STRATEGY_ID
    observations["strategy_version"] = STRATEGY_VERSION
    observations["source_quality"] = "import_validated"
    observations["alpha_mode"] = "nonlimit_low_turn_pcr_window"
    return signals, observations
