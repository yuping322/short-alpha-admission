"""C7 / RAMA (Regime-Adaptive Multi-Family Alpha), ported with substitutions.

Ports analysis_v2's C7 strategy (`analysis_v2/strategies/production/c7.py`):
regime-conditioned factor selection with AlphaForge-style dynamic
weighting (70% trailing-IC-based + 30% regime prior). analysis_v2
reports F2 (P6+C7+P7 fusion, 2018-2025 full-A) annual +72.3%, Sharpe
1.856, MDD -63.5%; C7 standalone +78.4%/1.698/MDD -80.1%. Per
`AMMUNITION_SOURCING_PLAN_20260720.md` Tier 2 #1, this is a Tier-2
candidate specifically *because* of that drawdown -- it is intended as
a small-weight sleeve under strong activation constraints, not a core
allocation, and its source numbers are pre-cost, pre-execution, and on
a different universe (see substitutions below).

=== Four documented substitutions vs. the analysis_v2 original ===

The original C7 uses CSI800 for regime detection and five factors
(`corr_c10_amt20`, `dim_quality`, `val_pb_amt_corr`,
`xa_qvix500_mom10_amt_corr`, a Baker-Wurgler-style sentiment reversal)
computed from analysis_v2's own factor cache. This project's data
contract does not have CSI800, a cross-asset QVIX-correlated momentum
factor, or a sentiment factor -- so this port substitutes:

1. **Index**: CSI1000 (this project's only benchmark dataset) instead
   of CSI800.
2. **Momentum family**: plain 20-day price momentum
   (``close.pct_change(20)``) instead of ``xa_qvix500_mom10_amt_corr``
   (cross-asset momentum needs QVIX/cross-asset data this project does
   not have).
3. **Reversal/sentiment family**: 5-day price reversal (``-ret_5d``)
   instead of ``baker_wurgler_sentiment`` (no sentiment data source).
4. **Low-vol/stability family**: rolling 10-day correlation between
   close and amount (a literal reading of the original's
   ``corr_c10_amt20`` name) rather than a verified reproduction of the
   original's exact formula, which was not available for direct
   inspection.

The quality family (``roe_waa`` + ``netprofit_yoy`` + ``ocf_to_profit``
via ``quality_factors.merge_quality_into_panel``) and value family
(``-pb``) are close matches to the original and use this project's
existing PIT-safe fundamental merge helper.

=== Regime detection (self-contained, not the project's canonical regime.py) ===

This mirrors the project's existing precedent of a strategy owning its
own internal regime-conditioning (see `rolling_ic_fusion.py`'s 4-tier
volatility risk control) rather than coupling to the shared
`regime.py` state machine, which uses a different taxonomy
(RISK_ON_DIFFUSION / STRESS / etc.) designed for cross-strategy
activation, not per-factor weighting.

    vol_60d            = benchmark daily_return.rolling(60).std()
    vol_percentile      = expanding rank_pct of vol_60d through each date
                          (causal -- never uses future volatility)
    is_high_vol         = vol_percentile >= 0.80
    efficiency_ratio_20 = abs(close_t - close_{t-20}) / sum(|daily diff|, 20)
    is_up / is_down      = efficiency_ratio_20 >= 0.3 and net move sign

    regime = HIGH_VOL if is_high_vol
             else BEAR if is_down
             else QUIET_UP if is_up
             else QUIET_NORMAL

=== Weighting ===

Per date: 70% trailing-60-day rank-IC-based weights (reusing
`rolling_ic_fusion._ic_to_weights` / `_compute_daily_rank_ic` /
`_compute_rolling_ic`) blended with 30% a regime-conditioned prior
table, re-normalized to sum to 1.

Selection: CSI1000, Top 50, equal weight, hold 10 days (matching this
project's other mid-frequency Window strategies; the original's exact
hold period was not available for direct verification).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission.schema import normalise_signals
from .quality_factors import merge_quality_into_panel, quality_score
from .rolling_ic_fusion import (
    _compute_daily_rank_ic,
    _compute_rolling_ic,
    _cross_sectional_zscore,
    _ic_to_weights,
)


STRATEGY_VERSION = "v1"

DEFAULT_TOP_N = 50
DEFAULT_HOLD_DAYS = 10
VOL_WINDOW = 60
TREND_WINDOW = 20
HIGH_VOL_PCTILE = 0.80
TREND_EFFICIENCY_THRESHOLD = 0.30

FACTOR_COLUMNS = ["low_vol_stability", "quality", "value", "momentum", "reversal"]

REGIME_PRIOR = {
    "QUIET_NORMAL": {"low_vol_stability": 0.30, "quality": 0.30, "value": 0.20, "momentum": 0.10, "reversal": 0.10},
    "HIGH_VOL": {"low_vol_stability": 0.35, "quality": 0.15, "value": 0.15, "momentum": 0.15, "reversal": 0.20},
    "QUIET_UP": {"low_vol_stability": 0.15, "quality": 0.25, "value": 0.15, "momentum": 0.35, "reversal": 0.10},
    "BEAR": {"low_vol_stability": 0.30, "quality": 0.30, "value": 0.20, "momentum": 0.05, "reversal": 0.15},
}


def _mature_daily_ic(
    daily_ic: pd.DataFrame,
    trade_dates: pd.DatetimeIndex,
    horizon: int,
) -> pd.DataFrame:
    """Move each forward-return label to the date it becomes observable."""
    if daily_ic.empty or horizon < 1:
        return daily_ic.copy()
    dates = pd.DatetimeIndex(pd.to_datetime(trade_dates)).sort_values().unique()
    label_dates = pd.DatetimeIndex(pd.to_datetime(daily_ic.index))
    positions = dates.get_indexer(label_dates)
    valid = (positions >= 0) & ((positions + horizon) < len(dates))
    if not valid.any():
        return pd.DataFrame(columns=daily_ic.columns,
                            index=pd.DatetimeIndex([], name="available_date"))
    matured = daily_ic.iloc[np.flatnonzero(valid)].copy()
    matured.index = dates.take(positions[valid] + horizon)
    matured.index.name = "available_date"
    return matured.sort_index()


def _classify_regime(benchmark: pd.DataFrame) -> pd.DataFrame:
    """Self-contained regime classifier scoped to this strategy (see docstring)."""
    frame = benchmark.sort_values("trade_date").reset_index(drop=True).copy()
    close = pd.to_numeric(frame["close"], errors="coerce")
    ret = pd.to_numeric(frame["daily_return"], errors="coerce")

    vol_60d = ret.rolling(VOL_WINDOW, min_periods=20).std()
    vol_pctile = vol_60d.expanding(min_periods=20).rank(pct=True)

    diff = close.diff()
    net_move = close - close.shift(TREND_WINDOW)
    path_length = diff.abs().rolling(TREND_WINDOW, min_periods=TREND_WINDOW // 2).sum()
    efficiency = (net_move.abs() / path_length.replace(0.0, np.nan)).fillna(0.0)

    is_high_vol = vol_pctile >= HIGH_VOL_PCTILE
    is_down = (efficiency >= TREND_EFFICIENCY_THRESHOLD) & (net_move < 0)
    is_up = (efficiency >= TREND_EFFICIENCY_THRESHOLD) & (net_move > 0)

    regime = np.select(
        [is_high_vol, is_down, is_up],
        ["HIGH_VOL", "BEAR", "QUIET_UP"],
        default="QUIET_NORMAL",
    )
    return pd.DataFrame({"trade_date": frame["trade_date"], "regime": regime})


def _compute_low_vol_stability(panel: pd.DataFrame) -> pd.Series:
    def _roll_corr(group: pd.DataFrame) -> pd.Series:
        return group["close"].rolling(10, min_periods=5).corr(group["amount_cny"])

    corr = panel.groupby("stock_code", group_keys=False)[["close", "amount_cny"]].apply(_roll_corr)
    corr.index = panel.index
    return corr.fillna(0.0)


def _compute_value(panel: pd.DataFrame) -> pd.Series:
    return -pd.to_numeric(panel.get("pb"), errors="coerce")


def _compute_momentum(panel: pd.DataFrame) -> pd.Series:
    return panel.groupby("stock_code", group_keys=False)["close"].transform(lambda x: x.pct_change(20))


def _compute_reversal(panel: pd.DataFrame) -> pd.Series:
    return -panel.groupby("stock_code", group_keys=False)["close"].transform(lambda x: x.pct_change(5))


def build_c7_regime_adaptive(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the C7 regime-adaptive multi-family alpha signal."""
    codes = data_provider.universe(pool, as_of=end or start)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=180)).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)

    db = data_provider.read("daily_basic", request)
    if not db.empty:
        panel = panel.merge(
            db[["stock_code", "trade_date", "pb"]],
            on=["stock_code", "trade_date"], how="left", validate="one_to_one",
        )
    else:
        panel["pb"] = np.nan

    panel = merge_quality_into_panel(panel, data_provider, request)

    benchmark = data_provider.read("benchmark_csi1000", request)
    if benchmark.empty:
        return pd.DataFrame(), pd.DataFrame()
    benchmark = benchmark.copy()
    benchmark["trade_date"] = pd.to_datetime(benchmark["trade_date"])
    regime_by_date = _classify_regime(benchmark)

    factor_values = {
        "low_vol_stability": _compute_low_vol_stability(panel),
        "value": _compute_value(panel),
        "momentum": _compute_momentum(panel),
        "reversal": _compute_reversal(panel),
    }
    for name, values in factor_values.items():
        panel[f"{name}_z"] = _cross_sectional_zscore(values, panel["trade_date"]).fillna(0.0)
    panel["quality_z"] = quality_score(panel).fillna(0.0)
    factor_zcols = [f"{name}_z" for name in FACTOR_COLUMNS]

    fwd_horizon = kwargs.get("hold_days", DEFAULT_HOLD_DAYS)
    ret = panel.groupby("stock_code", group_keys=False)["close"].transform(lambda x: x.pct_change())
    panel["fwd_ret"] = ret.groupby(panel["stock_code"], group_keys=False).transform(
        lambda x: x.shift(-fwd_horizon).rolling(fwd_horizon, min_periods=1).sum(),
    ).fillna(0.0)

    daily_ic = _compute_daily_rank_ic(panel, factor_zcols, "fwd_ret")
    factor_trade_dates = pd.DatetimeIndex(pd.to_datetime(sorted(panel["trade_date"].unique())))
    matured_ic = _mature_daily_ic(daily_ic, factor_trade_dates, fwd_horizon)
    rolling_ic = _compute_rolling_ic(matured_ic) if not matured_ic.empty else pd.DataFrame()

    panel["trade_date"] = pd.to_datetime(panel["trade_date"])
    panel = panel.merge(regime_by_date, on="trade_date", how="left")
    panel["regime"] = panel["regime"].fillna("QUIET_NORMAL")

    panel["score"] = 0.0
    trade_dates = sorted(panel["trade_date"].unique())
    latest_ic = None
    for d in trade_dates:
        mask = panel["trade_date"] == d
        prev_dates = rolling_ic.index[rolling_ic.index <= d] if not rolling_ic.empty else []
        if len(prev_dates) > 0:
            latest_ic = rolling_ic.loc[prev_dates[-1]]
        if latest_ic is not None and isinstance(latest_ic, pd.Series):
            ic_weights = _ic_to_weights(np.array([latest_ic.get(c, 0.0) for c in factor_zcols]))
        else:
            ic_weights = np.ones(len(factor_zcols)) / len(factor_zcols)

        regime_here = panel.loc[mask, "regime"].iloc[0] if mask.any() else "QUIET_NORMAL"
        prior = REGIME_PRIOR.get(regime_here, REGIME_PRIOR["QUIET_NORMAL"])
        prior_weights = np.array([prior[name] for name in FACTOR_COLUMNS])

        blended = 0.70 * ic_weights + 0.30 * prior_weights
        blended = blended / blended.sum()

        composite = pd.Series(0.0, index=panel.index)
        for j, col in enumerate(factor_zcols):
            composite += panel.loc[mask, col].rank(pct=True).fillna(0.5) * blended[j]
        panel.loc[mask, "score"] = composite

    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    panel = panel.dropna(subset=["score"])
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
        ["stock_daily", "daily_basic"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "c7_regime_adaptive_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:c7_regime_adaptive",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "regime_adaptive_multi_family"
    signals["alpha_tag"] = "c7_regime_adaptive"
    signals["capacity_tag"] = "medium"
    signals["defect_tags"] = "csi1000_not_csi800;momentum_and_sentiment_factors_substituted;high_drawdown_in_source;low_vol_stability_formula_unverified;no_trial_census"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "c7_regime_adaptive_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
