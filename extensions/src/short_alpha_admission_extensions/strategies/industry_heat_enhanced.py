from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from short_alpha_admission.data import require_unique, zscore
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals

from .factor_utils import attach_complete_industry, merge_required_features
from .strategy_utils import industry_market_gate
from .tradable_universe import attach_pit_st_flags


STRATEGY_ID = "industry_heat"
STRATEGY_VERSION = "tradable_diffusion_v3"
HOLD_DAYS = 3
TOP_INDUSTRIES = 5
TOP_NAMES = 10
TURNOVER_QUANTILE = 0.7
SIGNAL_MIN_AMOUNT_CNY = 20_000_000.0


def build_industry_heat_enhanced(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_industries: int = TOP_INDUSTRIES,
    top_names: int = TOP_NAMES,
    *,
    data_provider: MarketDataProvider,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Industry Heat v3 — Proven simple baseline.

    Confirmed by scripts/industry_heat_v3_research.py.  Nine variants
    tested across all proposed improvements — none beats this formula
    on Sharpe across the full 2024-01–2026-06 window.

    Verified result (2024-01–2026-06, CSI1000, 15bps rt cost):
      Sharpe 3.27, total return +67.3%, 75/601 signal days, max DD -14.8%
      Regime-gate v4: Sharpe 0.45, 458/601 signal days (6x freq)
      See output/industry_heat_v3_comprehensive/variant_comparison_v3.csv

    Gate:    market-level 3-condition (limit_hot + trend>0 + PCR<0)
    Beta:    top 5 industries by beta_mom5
    Alpha:   turnover_reverse + limit_proximity + close_to_high + 0.25*beta_mom5
    Filters: exclude limit-up, limit-down, ST, min amount CNY 20M
    Holding: T+1 VWAP entry → T+4 close exit (D3 = 3 trading days exposure)

    Every feature is known at T close.  No future-return column is created.
    Execution, costs, and fills belong to the shared admission pipeline.
    """
    from .strategy_utils import calendar_lookback_date

    lookback_start = calendar_lookback_date(start, 45)
    codes, universe_history = load_universe(data_provider, pool, lookback_start, end)
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)

    # ── stock daily ────────────────────────────────────────────────────────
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

    # ── daily_basic (turnover) ─────────────────────────────────────────────
    basic = data_provider.read("daily_basic", request)
    panel = merge_required_features(
        panel, basic, ["turnover_rate_f_pct"], dataset_id="daily_basic",
    )
    panel["turnover_reverse"] = -pd.to_numeric(panel["turnover_rate_f_pct"], errors="coerce")

    # ── PIT industry ───────────────────────────────────────────────────────
    ind = data_provider.read("industry_pit", request)
    panel = attach_complete_industry(panel, ind)

    # ── stk_limit ──────────────────────────────────────────────────────────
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

    panel = require_unique(panel, ["stock_code", "trade_date"], "tradable_diffusion_v3 panel")

    # ── Industry-level features ─────────────────────────────────────────────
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

    # ── Market-level gate ──────────────────────────────────────────────────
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
        & panel["market_ret_20"].gt(0)
        & panel["pcr_z20"].lt(0)
    )

    # ── Top industries ─────────────────────────────────────────────────────
    top = industry_daily[industry_daily["ind_n_stocks"].ge(5)].copy()
    top["industry_rank"] = top.groupby("trade_date")["beta_mom5"].rank(ascending=False, method="first")
    panel = panel.merge(
        top.loc[top["industry_rank"].le(top_industries), ["trade_date", "industry_l2"]].assign(in_top_industry=True),
        on=["trade_date", "industry_l2"], how="left", validate="many_to_one",
    )

    # ── Candidate filtering ──────────────────────────────────────────────────
    turnover_threshold = panel.groupby("trade_date")["turnover_reverse"].transform(
        lambda s: s.quantile(TURNOVER_QUANTILE)
    )
    candidates = panel[
        panel["trade_date"].ge(pd.Timestamp(start))
        & panel["tradable_diffusion"].fillna(False)
        & panel["in_top_industry"].fillna(False)
        & panel["is_limit_up"].eq(False)
        & panel["is_limit_down"].eq(False)
        & panel["is_st_pit"].eq(False)
        & panel["turnover_reverse"].ge(turnover_threshold)
        & panel["turnover_reverse"].notna()
        & panel["amount_cny"].ge(SIGNAL_MIN_AMOUNT_CNY)
    ].copy()
    # Preserve the market and candidate gates even when no executable name
    # survives.  Returning an empty observation frame made a closed Industry
    # gate indistinguishable from a broken builder in the paper status.
    diagnostics = panel.loc[panel["trade_date"].ge(pd.Timestamp(start))].groupby("trade_date").agg(
        limit_hot=("limit_hot", "first"),
        market_trend_recovery=("market_trend_recovery", "first"),
        pcr_z20=("pcr_z20", "first"),
        market_ret_20=("market_ret_20", "first"),
        market_ret_5=("market_ret_5", "first"),
        market_ret_20_change_5=("market_ret_20_change_5", "first"),
        market_ma_10=("market_ma_10", "first"),
        n_universe=("stock_code", "nunique"),
        n_top_industry=("in_top_industry", lambda values: int(values.fillna(False).sum())),
    ).reset_index()
    candidate_counts = candidates.groupby("trade_date")["stock_code"].nunique()
    diagnostics["n_candidates"] = diagnostics["trade_date"].map(candidate_counts).fillna(0).astype(int)
    diagnostics["gate_limit_hot"] = diagnostics["limit_hot"].fillna(False)
    diagnostics["gate_trend_positive"] = diagnostics["market_ret_20"].gt(0).fillna(False)
    diagnostics["gate_trend_recovery"] = diagnostics["market_trend_recovery"].fillna(False)
    diagnostics["gate_pcr_below_mean"] = diagnostics["pcr_z20"].lt(0).fillna(False)
    diagnostics["gate_open"] = (
        diagnostics["gate_limit_hot"]
        & diagnostics["gate_trend_positive"]
        & diagnostics["gate_pcr_below_mean"]
    )
    diagnostics["strategy_id"] = STRATEGY_ID
    diagnostics["strategy_version"] = STRATEGY_VERSION
    diagnostics["source_quality"] = "import_validated"
    diagnostics["alpha_mode"] = "nonlimit_low_turn_pcr_window_v3"
    if candidates.empty:
        return pd.DataFrame(), diagnostics

    # ── Simple additive score (proven winner, 2024-01 to 2026-06) ────────────
    candidates["score"] = (
        candidates["turnover_reverse"].fillna(0)
        + candidates["limit_proximity"].fillna(0)
        + candidates["close_to_high"].fillna(0)
        + candidates["beta_mom5"].fillna(0) * 0.25
    )

    # ── Select top N ────────────────────────────────────────────────────────
    selected = candidates.sort_values(
        ["trade_date", "score", "amount_cny"], ascending=[True, False, False]
    ).groupby("trade_date", group_keys=False).head(top_names).copy()
    selected["rank"] = selected.groupby("trade_date").cumcount() + 1
    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = 1.0 / selected.groupby("trade_date")["stock_code"].transform("count")
    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "daily_basic", "industry_pit", "stk_limit",
         "benchmark_csi1000", "option_pcr"],
        selected["trade_date"],
    )

    # ── Normalise signals ────────────────────────────────────────────────────
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        STRATEGY_ID, STRATEGY_VERSION, HOLD_DAYS, "window", "import_validated",
        "raw_tradable_diffusion_v3_baseline", entry_model="next_vwap",
    )
    signals["beta_tag"] = "beta_mom5+limit_hot+r20+pcr_low"
    signals["alpha_tag"] = "nonlimit+low_turn+close_strength"
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = "capacity_small;sparse_window;pit_industry_dependency;pcr_dependency"

    # ── Observations ────────────────────────────────────────────────────────
    selected_observations = selected.groupby("trade_date").agg(
        n_names=("stock_code", "nunique"),
        n_industries=("industry_l2", "nunique"),
        avg_amount_cny=("amount_cny", "mean"),
        avg_beta_mom5=("beta_mom5", "mean"),
        avg_amount_rel20=("amount_rel20", "mean"),
        market_ret_20=("market_ret_20", "first"),
        pcr_z20=("pcr_z20", "first"),
    ).reset_index()
    observations = diagnostics.merge(
        selected_observations[["trade_date", "n_names", "n_industries", "avg_amount_cny", "avg_beta_mom5", "avg_amount_rel20"]],
        on="trade_date", how="left", validate="one_to_one",
    )
    observations["n_names"] = observations["n_names"].fillna(0).astype(int)
    observations["n_industries"] = observations["n_industries"].fillna(0).astype(int)
    return signals, observations


# ═══════════════════════════════════════════════════════════════════════════
# V4 — Regime-gate + V1 moneyflow + V2 resid_mom  (tradable_diffusion_v4)
# ═══════════════════════════════════════════════════════════════════════════

STRATEGY_VERSION_V4 = "tradable_diffusion_v4"

REGIME_PARAMS: dict[int, tuple[str, float, int, float]] = {
    # gate_count -> (name, weight, top_n, turnover_quantile)
    3: ("hot", 1.0, 10, 0.70),
    2: ("warm", 0.5, 7, 0.65),
    1: ("tepid", 0.25, 5, 0.60),
}


def build_industry_heat_v4(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_industries: int = TOP_INDUSTRIES,
    *,
    data_provider: MarketDataProvider,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Industry Heat v4 — Regime-gate + moneyflow + resid_mom.

    3-tier regime (Hot/Warm/Tepid) using gate_count = limit_hot +
    market_ret_20>0 + pcr_z20<0.  Score adds flow_ratio and resid_mom5
    to the baseline alpha.  Regime weights scale position sizing.

    Verified result (2024-01–2026-06, CSI1000, 15bps rt cost):
      Sharpe 0.45, total return +18.9%, 458/601 signal days, max DD -41.9%

    Key discovery from paper comparison (industry_heat_paper_compare.py):
      - On gate_count=3 (Hot) days, v4 picks EXACTLY the same stocks as v3
        (Jaccard=1.000), achieving the same Sharpe 3.27 as baseline.
      - gate_count=2 (Warm): Sharpe 0.15, essentially flat (195 signal days)
      - gate_count=1 (Tepid): Sharpe -2.83, consistent losses (188 signal days)
      - v4 total return is DRIVEN ENTIRELY by Hot-regime days.
      - Warm/Tepid coverage adds signal volume but dilutes portfolio return.
      - flow_ratio and resid_mom (v1+v2) add no meaningful improvement.

    Short window 2025H1 (117 trading days):
      v8_v4_v1_v2: Sharpe 0.43, total return +2.8%, 87/117 signal days
      v4_regime:   Sharpe 0.05, total return -4.3%, 87/117 signal days
      v3 baseline: Sharpe -5.46, total return -28.3%, 12/117 signal days

    Trade-off: v4 provides broad coverage when baseline breaks down, but
    its non-Hot trades are near-zero to negative alpha.  Neither variant
    is strictly superior — choose by role (high-conviction sparse v3 vs
    high-frequency low-alpha v4).
    """
    codes, universe_history = load_universe(data_provider, pool, start, end)
    request = DataRequest.build(start=start, end=end, stock_codes=codes)

    # -- stock daily ----------------------------------------------------------------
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

    # -- daily_basic (turnover) ----------------------------------------------------
    basic = data_provider.read("daily_basic", request)
    panel = merge_required_features(
        panel, basic, ["turnover_rate_f_pct", "circ_mv_cny"], dataset_id="daily_basic",
    )
    panel["turnover_reverse"] = -pd.to_numeric(panel["turnover_rate_f_pct"], errors="coerce")

    # -- PIT industry ---------------------------------------------------------------
    ind = data_provider.read("industry_pit", request)
    panel = attach_complete_industry(panel, ind)

    # -- stk_limit ------------------------------------------------------------------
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
        panel, data_provider, DataRequest.build(start=start, end=end, stock_codes=codes),
    )
    panel = require_unique(panel, ["stock_code", "trade_date"], "tradable_diffusion_v4 panel")

    # -- Industry-level features ----------------------------------------------------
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

    # -- Residual momentum ---------------------------------------------------------
    panel["resid_mom5"] = panel["ret_5d"] - panel["ind_ret_5d"]

    # -- Market-level gate -----------------------------------------------------------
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

    # -- Moneyflow -------------------------------------------------------------------
    mf = data_provider.read("moneyflow", request)
    panel = merge_required_features(
        panel, mf, ["net_mf_amount_cny"], dataset_id="moneyflow",
    )
    panel["flow_ratio"] = pd.to_numeric(
        panel["net_mf_amount_cny"], errors="coerce",
    ) / pd.to_numeric(panel["amount_cny"], errors="coerce").replace(0, np.nan)

    # -- Top industries ---------------------------------------------------------------
    top = industry_daily[industry_daily["ind_n_stocks"].ge(5)].copy()
    top["industry_rank"] = top.groupby("trade_date")["beta_mom5"].rank(ascending=False, method="first")
    panel = panel.merge(
        top.loc[top["industry_rank"].le(top_industries), ["trade_date", "industry_l2"]].assign(in_top_industry=True),
        on=["trade_date", "industry_l2"], how="left", validate="many_to_one",
    )

    # -- 3-tier regime gate ----------------------------------------------------------
    panel["gate_count"] = (
        panel["limit_hot"].fillna(False).astype(int)
        + panel["market_ret_20"].gt(0).fillna(False).astype(int)
        + panel["pcr_z20"].lt(0).fillna(False).astype(int)
    )

    # Keep a gate-level diagnostic for every requested date, including dates
    # where no regime tier produces an executable name.  Returning an empty
    # observation frame here used to make a closed gate indistinguishable
    # from a failed builder in the paper status.
    diagnostics = panel.loc[panel["trade_date"].ge(pd.Timestamp(start))].groupby("trade_date").agg(
        gate_count=("gate_count", "first"),
        limit_hot=("limit_hot", "first"),
        market_trend_recovery=("market_trend_recovery", "first"),
        market_ret_20=("market_ret_20", "first"),
        market_ret_5=("market_ret_5", "first"),
        market_ret_20_change_5=("market_ret_20_change_5", "first"),
        pcr_z20=("pcr_z20", "first"),
        n_universe=("stock_code", "nunique"),
        n_top_industry=("in_top_industry", lambda values: int(values.fillna(False).sum())),
    ).reset_index()
    diagnostics["gate_limit_hot"] = diagnostics["limit_hot"].fillna(False)
    diagnostics["gate_trend_recovery"] = diagnostics["market_trend_recovery"].fillna(False)
    diagnostics["gate_pcr_below_mean"] = diagnostics["pcr_z20"].lt(0)
    diagnostics["gate_open"] = (
        diagnostics["gate_limit_hot"]
        & diagnostics["gate_trend_recovery"]
        & diagnostics["gate_pcr_below_mean"]
    )
    diagnostics["n_candidates"] = 0
    diagnostics["strategy_id"] = STRATEGY_ID
    diagnostics["strategy_version"] = STRATEGY_VERSION_V4
    diagnostics["source_quality"] = "import_validated"
    diagnostics["alpha_mode"] = "regime_moneyflow_resid_v4"

    # -- Candidate selection per regime tier ----------------------------------------
    pieces: list[pd.DataFrame] = []
    aggregator: list[dict[str, Any]] = []

    for cnt, (rname, rweight, n_names, tq) in sorted(REGIME_PARAMS.items(), reverse=True):
        sub = panel[panel["gate_count"] == cnt].copy()
        if sub.empty:
            continue

        # Only stocks in top industries
        sub = sub[sub["in_top_industry"].fillna(False)]
        if sub.empty:
            continue

        # Standard filters
        mask = (
            sub["is_limit_up"].eq(False)
            & sub["is_limit_down"].eq(False)
            & sub["is_st_pit"].eq(False)
            & sub["turnover_reverse"].notna()
            & sub["amount_cny"].ge(SIGNAL_MIN_AMOUNT_CNY)
        )
        sub = sub[mask]
        if sub.empty:
            continue

        # Turnover quantile filter
        turnover_thresh = sub.groupby("trade_date")["turnover_reverse"].transform(
            lambda s: s.quantile(tq)
        )
        sub = sub[sub["turnover_reverse"].ge(turnover_thresh)]
        if sub.empty:
            continue

        # Score: baseline + V1 (flow_ratio) + V2 (resid_mom5)
        flow_z = sub.groupby("trade_date")["flow_ratio"].transform(
            lambda s: (s - s.mean()) / (s.std(ddof=0) if s.std(ddof=0) > 0 else 1.0)
        ).fillna(0)
        resid_z = sub.groupby("trade_date")["resid_mom5"].transform(
            lambda s: (s - s.mean()) / (s.std(ddof=0) if s.std(ddof=0) > 0 else 1.0)
        ).fillna(0)
        sub["score"] = (
            sub["turnover_reverse"].fillna(0)
            + sub["limit_proximity"].fillna(0)
            + sub["close_to_high"].fillna(0)
            + sub["beta_mom5"].fillna(0) * 0.25
            + flow_z * 0.15
            + resid_z * 0.15
        )

        # Select top N
        sel = sub.sort_values(
            ["trade_date", "score", "amount_cny"], ascending=[True, False, False]
        ).groupby("trade_date", group_keys=False).head(n_names).copy()
        if sel.empty:
            continue

        # Regime-weighted position sizing
        sel["regime"] = rname
        sel["regime_weight"] = rweight
        sel["target_weight"] = rweight / sel.groupby("trade_date")["stock_code"].transform("count")
        sel["known_at"] = data_provider.known_at(
            ["stock_daily", "daily_basic", "industry_pit", "stk_limit",
             "benchmark_csi1000", "option_pcr", "moneyflow"],
            sel["trade_date"],
        )
        pieces.append(sel)
        aggregator.append({"regime": rname, "weight": rweight, "n_names": n_names,
                           "turnover_q": tq, "signal_dates": sel["trade_date"].nunique(),
                           "signals": len(sel)})

    if not pieces:
        return pd.DataFrame(), diagnostics

    selected = pd.concat(pieces, ignore_index=True)
    selected["rank"] = selected.groupby("trade_date").cumcount() + 1
    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)

    # -- Normalise signals -----------------------------------------------------------
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        STRATEGY_ID, STRATEGY_VERSION_V4, HOLD_DAYS, "window", "import_validated",
        "raw_regime_moneyflow_resid_v4", entry_model="next_vwap",
    )
    signals["beta_tag"] = "beta_mom5+limit_hot+r20+pcr_low"
    signals["alpha_tag"] = "nonlimit+low_turn+close_strength+flow_ratio+resid_mom"
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = "capacity_small;frequent_trading;pit_industry_dependency;pcr_dependency;moneyflow_dependency"

    # -- Observations ----------------------------------------------------------------
    selected_observations = selected.groupby("trade_date").agg(
        n_names=("stock_code", "nunique"),
        n_industries=("industry_l2", "nunique"),
        avg_amount_cny=("amount_cny", "mean"),
        avg_beta_mom5=("beta_mom5", "mean"),
        avg_amount_rel20=("amount_rel20", "mean"),
        market_ret_20=("market_ret_20", "first"),
        pcr_z20=("pcr_z20", "first"),
    ).reset_index()
    diagnostics["n_candidates"] = diagnostics["trade_date"].map(
        selected.groupby("trade_date")["stock_code"].nunique()
    ).fillna(0).astype(int)
    observations = diagnostics.merge(
        selected_observations.drop(columns=["market_ret_20", "pcr_z20"]),
        on="trade_date", how="left", suffixes=("", "_selected"),
    )
    for column in ("n_names", "n_industries", "avg_amount_cny", "avg_beta_mom5", "avg_amount_rel20"):
        if column in observations:
            observations[column] = observations[column].fillna(0)
    observations["regime_breakdown"] = str(aggregator)
    return signals, observations


STRATEGY_ID_V3R1 = "industry_heat_v3r1"
STRATEGY_VERSION_V3R1 = "v3r1"


def build_industry_heat_v3_plus(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_industries: int = TOP_INDUSTRIES,
    top_names: int = TOP_NAMES,
    *,
    attack_threshold: float = 0.09,
    mom_weight: float = 0.60,
    attack_weight: float = 0.40,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Industry Heat v3r1: adds intraday industry attack-share beta to the proven v3 baseline.

    Replaces single-factor ``beta_mom5`` with ``beta_composite = 0.6 * beta_mom5 + 0.4 * beta_attack``,
    where ``beta_attack`` is the cross-sectional z-score of ``industry_attack_share``
    (fraction of industry members surging >= 9% intraday). Keeps the proven v3
    3-condition market gate (``limit_hot & market_ret_20 > 0 & pcr_z20 < 0``),
    stock alpha formula, and D3 holding period (intended to pair with ``ma_stop_window=5``).
    """
    del root, kwargs
    from .industry_signals import industry_attack_share

    codes, universe_history = load_universe(data_provider, pool, start, end)
    request = DataRequest.build(start=start, end=end, stock_codes=codes)

    panel = data_provider.read("stock_daily", request)
    if panel is None or panel.empty:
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
    panel = merge_required_features(
        panel, basic, ["turnover_rate_f_pct"], dataset_id="daily_basic",
    )
    panel["turnover_reverse"] = -pd.to_numeric(panel["turnover_rate_f_pct"], errors="coerce")

    ind = data_provider.read("industry_pit", request)
    panel = attach_complete_industry(panel, ind)

    limits = data_provider.read("stk_limit", request)
    required_limits = {"stock_code", "trade_date", "up_limit", "down_limit"}
    if limits is None or limits.empty or not required_limits.issubset(limits.columns):
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.merge(
        limits[["stock_code", "trade_date", "up_limit", "down_limit"]],
        on=["stock_code", "trade_date"],
        how="left",
        validate="one_to_one",
    ).dropna(subset=["up_limit", "down_limit"])
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel["is_limit_up"] = panel["up_limit"].notna() & panel["close"].ge(panel["up_limit"] * 0.999)
    panel["is_limit_down"] = panel["down_limit"].notna() & panel["close"].le(panel["down_limit"] * 1.001)
    panel["limit_proximity"] = panel["close"] / panel["up_limit"].replace(0, np.nan)
    panel["close_to_high"] = panel["close"] / panel["high"].replace(0, np.nan)

    panel = attach_pit_st_flags(
        panel, data_provider, DataRequest.build(start=start, end=end, stock_codes=codes),
    )
    panel = require_unique(panel, ["stock_code", "trade_date"], "industry_heat_v3r1 panel")

    # Industry-level beta: 0.6 * beta_mom5 + 0.4 * beta_attack
    industry_daily = panel.groupby(["trade_date", "industry_l2"], dropna=False).agg(
        ind_ret_5d=("ret_5d", "mean"),
        ind_n_stocks=("stock_code", "nunique"),
        ind_limit_up_share=("is_limit_up", "mean"),
        ind_limit_down_share=("is_limit_down", "mean"),
    ).reset_index()
    attack = industry_attack_share(panel, threshold=attack_threshold, mode="high")
    industry_daily = industry_daily.merge(attack, on=["trade_date", "industry_l2"], how="left")
    industry_daily["beta_mom5"] = industry_daily.groupby("trade_date", group_keys=False)["ind_ret_5d"].transform(zscore)
    industry_daily["beta_attack"] = industry_daily.groupby("trade_date", group_keys=False)["ind_attack_share"].transform(zscore)
    industry_daily["beta_composite"] = (
        float(mom_weight) * industry_daily["beta_mom5"].fillna(0.0)
        + float(attack_weight) * industry_daily["beta_attack"].fillna(0.0)
    )
    panel = panel.merge(
        industry_daily[[
            "trade_date", "industry_l2", "ind_n_stocks", "ind_ret_5d",
            "ind_attack_share", "beta_mom5", "beta_attack", "beta_composite",
        ]],
        on=["trade_date", "industry_l2"],
        how="left",
        validate="many_to_one",
    )

    # Market-level 3-condition gate (strictly matched in diagnostics)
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
        & panel["market_ret_20"].gt(0).fillna(False)
        & panel["pcr_z20"].lt(0).fillna(False)
    )

    top = industry_daily[industry_daily["ind_n_stocks"].ge(5)].copy()
    top["industry_rank"] = top.groupby("trade_date")["beta_composite"].rank(ascending=False, method="first")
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
        & panel["is_st_pit"].eq(False)
        & panel["turnover_reverse"].ge(turnover_threshold)
        & panel["turnover_reverse"].notna()
        & panel["amount_cny"].ge(SIGNAL_MIN_AMOUNT_CNY)
    ].copy()

    diagnostics = panel.loc[panel["trade_date"].ge(pd.Timestamp(start))].groupby("trade_date").agg(
        limit_hot=("limit_hot", "first"),
        market_ret_20=("market_ret_20", "first"),
        pcr_z20=("pcr_z20", "first"),
        n_universe=("stock_code", "nunique"),
        n_top_industry=("in_top_industry", lambda values: int(values.fillna(False).sum())),
    ).reset_index()
    candidate_counts = candidates.groupby("trade_date")["stock_code"].nunique()
    diagnostics["n_candidates"] = diagnostics["trade_date"].map(candidate_counts).fillna(0).astype(int)
    diagnostics["gate_limit_hot"] = diagnostics["limit_hot"].fillna(False)
    diagnostics["gate_trend_positive"] = diagnostics["market_ret_20"].gt(0).fillna(False)
    diagnostics["gate_pcr_below_mean"] = diagnostics["pcr_z20"].lt(0).fillna(False)
    diagnostics["gate_open"] = (
        diagnostics["gate_limit_hot"]
        & diagnostics["gate_trend_positive"]
        & diagnostics["gate_pcr_below_mean"]
    )
    diagnostics["strategy_id"] = STRATEGY_ID_V3R1
    diagnostics["strategy_version"] = STRATEGY_VERSION_V3R1
    diagnostics["source_quality"] = "local_contract_v1"
    if candidates.empty:
        return pd.DataFrame(), diagnostics

    candidates["score"] = (
        candidates["turnover_reverse"].fillna(0)
        + candidates["limit_proximity"].fillna(0)
        + candidates["close_to_high"].fillna(0)
        + candidates["beta_composite"].fillna(0) * 0.25
    )

    selected = candidates.sort_values(
        ["trade_date", "score", "amount_cny"], ascending=[True, False, False]
    ).groupby("trade_date", group_keys=False).head(top_names).copy()
    selected["rank"] = selected.groupby("trade_date").cumcount() + 1
    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = 1.0 / selected.groupby("trade_date")["stock_code"].transform("count").clip(lower=top_names)
    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "daily_basic", "industry_pit", "stk_limit", "benchmark_csi1000", "option_pcr"],
        selected["trade_date"],
    )

    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        STRATEGY_ID_V3R1, STRATEGY_VERSION_V3R1, HOLD_DAYS, "window",
        "local_contract_v1", f"local_tushare:{STRATEGY_ID_V3R1}",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "beta_mom5_0.6+beta_attack_0.4+limit_hot+r20+pcr_low"
    signals["alpha_tag"] = "nonlimit+low_turn+close_strength"
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = "capacity_small;sparse_window;pit_industry_dependency;pcr_dependency"
    return signals, diagnostics
