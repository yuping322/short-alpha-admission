"""Cascade regime-transition sleeve (Phase B) -- an independent, tradeable strategy.

Phase A (`cascade_features.py` + `cascade_model.py`) only produces a
research signal consumed by `ops/regime_check.py`'s OBSERVE_ONLY
channel -- it never emits a tradeable position and never touches any
strategy's PnL. Phase B elevates that signal into an actual strategy
registered in this file: a simple short-cycle base selection that is
overridden to full cash whenever the Cascade model's P(TD) (probability
of a transition into a down/trending-down regime) exceeds a threshold,
mirroring analysis_v2's documented override rule (P(TD) > 0.75 -> cash;
`docs/research/research_findings_consolidated.md`).

=== Fail-closed by construction ===

This strategy calls ``load_cascade_model(..., require_frozen=True)``.
The only coefficient artifact shipped with this project
(`resources/config/regime/cascade_lr_v1.json`) is an explicit
``PLACEHOLDER_NOT_FOR_ADMISSION_USE`` (all-zero coefficients) -- so
this strategy **cannot currently run** and will raise
``CascadeModelError`` on any admission attempt. This is intentional,
not a bug: the alternative (silently falling back to a constant-0.5,
never-overriding placeholder) would produce numbers indistinguishable
from a real signal. See `cascade_model.py`'s module docstring. Once a
real ``status: FROZEN`` artifact replaces the placeholder, this
strategy will run without any code change.

=== Base selection (deliberately simple; not a reproduction of analysis_v2 Phase 3) ===

analysis_v2's own "10-day factor base" is a regime-conditioned
multi-factor engine (Phase 3 of its own research pipeline) that was not
available for direct inspection or migration. Rather than leave the
base undefined, this module uses a simple, self-contained two-factor
composite so the override mechanism has something real to gate:

    momentum_20d = close.pct_change(20)
    lowvol_20d   = -ts_std(daily_return, 20)
    score        = mean(rank_pct(momentum_20d), rank_pct(lowvol_20d))
    selection: CSI1000, Top 50, equal weight, hold 10 days

This base is intentionally not tuned or claimed to be strong on its
own -- its only job here is to give the Cascade override something
concrete to act on. If this sleeve is ever promoted, the base should be
revisited independently of the override mechanism.

=== Override rule ===

    P(TD) > CASCADE_OVERRIDE_THRESHOLD (0.75) on trade date t
        -> emit NO signal for t (full cash for that day's rebalance)
    else
        -> emit the base selection for t
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from short_alpha_admission_extensions.research.cascade_features import compute_cascade_features
from short_alpha_admission_extensions.research.cascade_model import load_cascade_model
from short_alpha_admission_extensions.resource_catalog import resource_path
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals


STRATEGY_VERSION = "v1"

DEFAULT_TOP_N = 50
DEFAULT_HOLD_DAYS = 10
MOMENTUM_WINDOW = 20
VOL_WINDOW = 20
CASCADE_OVERRIDE_THRESHOLD = 0.75

DEFAULT_CASCADE_CONFIG = resource_path("config", "regime", "cascade_lr_v1.json")


def _compute_base_score(panel: pd.DataFrame) -> pd.Series:
    momentum = panel.groupby("stock_code", group_keys=False)["close"].transform(
        lambda x: x.pct_change(MOMENTUM_WINDOW),
    )
    daily_ret = panel.groupby("stock_code", group_keys=False)["close"].transform(lambda x: x.pct_change())
    lowvol = -daily_ret.groupby(panel["stock_code"], group_keys=False).transform(
        lambda x: x.rolling(VOL_WINDOW, min_periods=5).std(),
    )
    momentum_rank = momentum.groupby(panel["trade_date"], group_keys=False).rank(pct=True)
    lowvol_rank = lowvol.groupby(panel["trade_date"], group_keys=False).rank(pct=True)
    return (momentum_rank + lowvol_rank) / 2.0


def build_cascade_sleeve(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    cascade_config: Path | None = None,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the Cascade sleeve signal (fails closed unless a real FROZEN model is configured)."""
    model = load_cascade_model(cascade_config or DEFAULT_CASCADE_CONFIG, require_frozen=True)

    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=90)).strftime("%Y-%m-%d")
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
        return pd.DataFrame(), pd.DataFrame()
    benchmark = benchmark.copy()
    benchmark["trade_date"] = pd.to_datetime(benchmark["trade_date"])
    features = compute_cascade_features(benchmark)
    scored = model.score(features)
    scored["trade_date"] = pd.to_datetime(scored["trade_date"])
    override_dates = set(scored.loc[scored["p_td"] > CASCADE_OVERRIDE_THRESHOLD, "trade_date"])

    panel["score"] = _compute_base_score(panel)
    panel["trade_date"] = pd.to_datetime(panel["trade_date"])
    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    panel = panel[~panel["trade_date"].isin(override_dates)]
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
        ["stock_daily", "benchmark_csi1000"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "cascade_regime_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:cascade_sleeve",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "regime_transition_gated_momentum_lowvol"
    signals["alpha_tag"] = "cascade_regime"
    signals["capacity_tag"] = "medium"
    signals["defect_tags"] = "requires_real_frozen_model_not_yet_available;base_selection_is_placeholder_not_analysis_v2_phase3;csi1000_not_csi300;no_trial_census"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "cascade_regime_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
