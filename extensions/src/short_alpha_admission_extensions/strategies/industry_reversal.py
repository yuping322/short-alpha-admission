"""Industry reversal strategy (SW L2 sector mean-reversion).

Ports analysis_v2's registered production factors
``industry_reversal_20d`` / ``industry_reversal_60d``
(docs/research/industry_reversal_ic.md,
industry_reversal_production_registration.md): factor value = -(industry
trailing N-day cumulative return), i.e. the more beaten-down an industry,
the higher its reversal score. Walk-forward evidence (CSI1000, IS
2023-2025 / OOS 2026): 20d OOS IC +0.055 / IR +0.49; 60d OOS IC +0.132 /
IR +1.05 -- OOS IC exceeds IS (a healthy, non-decaying direction).

This is genuinely orthogonal to the registry's existing ``industry_heat``
family, which bets on sector **momentum/diffusion** (buy hot sectors);
industry reversal is the opposite mechanism (buy weak sectors).

=== Domain substitution ===

analysis_v2 aggregated at SW L1 (~31 industries). This project's
``industry_pit`` only exposes SW L2 (~91 industries), so aggregation is
at L2. A stock's score is its industry's reversal factor; all stocks in
the weakest industries are bought equal-weight.

Selection: CSI1000, rank stocks by their industry reversal factor, take
Top-N, equal weight, hold 20 days.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals
from .industry_signals import attach_industry, industry_reversal_factor


STRATEGY_VERSION = "v1"

DEFAULT_TOP_N = 60
DEFAULT_HOLD_DAYS = 20
DEFAULT_WINDOW = 60


def build_industry_reversal(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    window: int = DEFAULT_WINDOW,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the industry reversal signal."""
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=int(window * 2.2))).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    panel = attach_industry(panel, data_provider, request)

    rev = industry_reversal_factor(panel, window)
    panel = panel.merge(rev, on=["trade_date", "industry_l2"], how="left")
    panel["score"] = panel["ind_reversal"]

    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    panel = panel[panel["industry_l2"] != "UNKNOWN"]
    panel = panel.dropna(subset=["score"])
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected = (
        panel.sort_values(["trade_date", "score"], ascending=[True, False])
        .groupby("trade_date", group_keys=False)
        .head(top_n)
        .copy()
    )
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = 1.0 / selected.groupby("trade_date")["stock_code"].transform("count")

    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "industry_pit"], selected["trade_date"]
    )
    from .factor_utils import filter_tradable_pit
    selected = filter_tradable_pit(selected, data_provider, start, end)
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "industry_reversal_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:industry_reversal",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "industry_reversal"
    signals["alpha_tag"] = "industry_reversal"
    signals["capacity_tag"] = "large"
    signals["defect_tags"] = "sw_l2_not_l1;csi1000_domain;no_in_project_recompute;industry_beta_bet"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "industry_reversal_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
