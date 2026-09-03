"""Regime-timing sleeve -- a base selection gated by the bull-bear indicator.

Same "base selection + regime gate -> cash in adverse regime" pattern as
cascade_sleeve.py, but with a **computable** gate: the bull-bear
indicator (realized-vol / turnover ratio + MA20/MA60 crossover, webcli
Huatai replication). Unlike cascade_regime_v1 -- which fails closed
because its gate needs a frozen LR model this project doesn't have --
this sleeve **can actually run** on existing data.

  gate: on each trade date, bull_bear_regime.is_bull (as of t-1)
        -> bear day -> emit no signal (full cash for that rebalance)
        -> bull day -> emit the base selection
  base: 20d momentum + 20d low-vol, equal-weight, Top-N (the same simple
        base as cascade_sleeve -- intentionally not tuned; its only job is
        to give the gate something concrete to act on).

Evidence: the bull-bear ratio is reported (webcli) to correlate ~-0.55
with the broad market and be "uncorrelated with all existing alpha
sources"; it was NOT OOS-tested there. This sleeve is therefore
exploratory -- the admission run is its first evidence.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals
from .factor_utils import merge_required_features
from .market_regime_signals import bull_bear_regime, universe_turnover_by_date


STRATEGY_VERSION = "v1"

DEFAULT_TOP_N = 50
DEFAULT_HOLD_DAYS = 10
MOMENTUM_WINDOW = 20
VOL_WINDOW = 20


def _base_score(panel: pd.DataFrame) -> pd.Series:
    momentum = panel.groupby("stock_code", group_keys=False)["close"].transform(
        lambda x: x.pct_change(MOMENTUM_WINDOW),
    )
    daily_ret = panel.groupby("stock_code", group_keys=False)["close"].transform(lambda x: x.pct_change())
    lowvol = -daily_ret.groupby(panel["stock_code"], group_keys=False).transform(
        lambda x: x.rolling(VOL_WINDOW, min_periods=5).std(),
    )
    mom_rank = momentum.groupby(panel["trade_date"], group_keys=False).rank(pct=True)
    lowvol_rank = lowvol.groupby(panel["trade_date"], group_keys=False).rank(pct=True)
    return (mom_rank + lowvol_rank) / 2.0


def build_regime_timing_sleeve(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the bull-bear-gated momentum/low-vol sleeve."""
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=260)).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)

    benchmark = data_provider.read("benchmark_csi1000", request)
    if benchmark.empty:
        raise ValueError("benchmark_csi1000 is required for regime_timing_sleeve_v1")

    # Universe-level turnover proxy (needs daily_basic).
    db = data_provider.read("daily_basic", request)
    panel = merge_required_features(
        panel, db, ["turnover_rate_f_pct"], dataset_id="daily_basic",
    )
    turnover_by_date = universe_turnover_by_date(panel)

    regime = bull_bear_regime(benchmark, turnover_by_date)
    regime["trade_date"] = pd.to_datetime(regime["trade_date"])
    # Gate on yesterday's regime (T-1-known): shift is_bull forward one day.
    regime = regime.sort_values("trade_date")
    regime["is_bull_yday"] = regime["is_bull"].shift(1)
    bull_dates = set(regime.loc[regime["is_bull_yday"] == True, "trade_date"])  # noqa: E712

    panel["score"] = _base_score(panel)
    panel["trade_date"] = pd.to_datetime(panel["trade_date"])
    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    panel = panel[panel["trade_date"].isin(bull_dates)]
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
        ["stock_daily", "benchmark_csi1000", "daily_basic"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "regime_timing_sleeve_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:regime_timing_sleeve",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "bull_bear_gated_momentum_lowvol"
    signals["alpha_tag"] = "regime_timing_sleeve"
    signals["capacity_tag"] = "medium"
    signals["defect_tags"] = "bull_bear_uses_universe_turnover_proxy;base_selection_untuned;gate_not_oos_tested;no_trial_census"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "regime_timing_sleeve_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
