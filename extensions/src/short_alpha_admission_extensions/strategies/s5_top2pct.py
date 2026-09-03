"""S5 low-vol momentum, Top-2% linear-weighted variant.

Ports the qsearch "S5_低波动率动量" 5-factor composite
(`best_for_live_trading/strategies/s5_lowvol_momentum.py`: equal-weight
rank fusion of moneyflow strength + 52-week-high + 10d momentum + 5d
momentum + 20d low-vol, historically run at Top 10% equal weight) at
the "S5@Top2% + linear weighting" configuration identified as the
best risk-adjusted point in qsearch's own cross-branch iteration
(`跨分支最优组合_v7_最终推荐.json`: Sharpe 0.860, annual +17.9%,
MDD -21.6%, IS 2020-2024 Sharpe 0.876, OOS-2025 Sharpe 1.011, OOS-2026
Sharpe 0.269).

Formula (frozen; the qsearch source explicitly recommends this
configuration over Top-1% -- Top-1% has a higher IS Sharpe but a
confirmed OOS-2026 breakdown, see the source JSON's ``warning`` block):

    F15 = buy_lg_vol / (buy_lg_vol + sell_lg_vol)      (moneyflow strength)
    F7  = close / rolling_max(high, 252)                (52-week-high proximity)
    F2  = close.pct_change(10)                          (10d momentum)
    F1  = close.pct_change(5)                           (5d momentum)
    F3  = -rolling_std(returns, 20)                      (20d low-vol)
    score = mean(rank_pct(F15), rank_pct(F7), rank_pct(F2), rank_pct(F1), rank_pct(F3))
    selection: CSI1000, Top 2% by score
    weighting: linear -- weight_i proportional to rank position (higher
               score gets a larger weight), not equal weight
    hold: 5 trading days

=== Domain substitution ===

The qsearch source ran this configuration on CSI500 (see the source
JSON's ``config.pool: "csi500"``). This builder defaults to CSI1000
instead, matching every other strategy in this registry -- the
reference Sharpe/return numbers above are therefore not directly
comparable to this project's admission run until re-verified on the
same universe.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals
from .factor_utils import merge_required_features


STRATEGY_VERSION = "v1"

TOP_PCT = 0.02
DEFAULT_HOLD_DAYS = 5
HIGH_WINDOW = 252
HIGH_MIN_PERIODS = 60
VOL_WINDOW = 20

FACTOR_WEIGHTS = {
    "f15_moneyflow": 0.20,
    "f7_high_52w": 0.20,
    "f2_mom_10": 0.20,
    "f1_mom_5": 0.20,
    "f3_lowvol_20": 0.20,
}


def _compute_f15_moneyflow(panel: pd.DataFrame) -> pd.Series:
    buy = pd.to_numeric(panel["buy_lg_vol"], errors="coerce").fillna(0.0)
    sell = pd.to_numeric(panel["sell_lg_vol"], errors="coerce").fillna(0.0)
    denom = buy + sell
    return (buy / denom.replace(0.0, np.nan)).fillna(0.5)


def _compute_f7_high_52w(panel: pd.DataFrame) -> pd.Series:
    max_high = panel.groupby("stock_code", group_keys=False)["high"].transform(
        lambda x: x.rolling(HIGH_WINDOW, min_periods=HIGH_MIN_PERIODS).max(),
    )
    return panel["close"] / max_high.replace(0.0, np.nan)


def _compute_horizon_momentum(panel: pd.DataFrame, window: int) -> pd.Series:
    return panel.groupby("stock_code", group_keys=False)["close"].transform(
        lambda x: x.pct_change(window),
    )


def _compute_f3_lowvol(panel: pd.DataFrame) -> pd.Series:
    returns = panel.groupby("stock_code", group_keys=False)["close"].transform(
        lambda x: x.pct_change(),
    )
    vol = returns.groupby(panel["stock_code"], group_keys=False).transform(
        lambda x: x.rolling(VOL_WINDOW, min_periods=5).std(),
    )
    return -vol


def build_s5_top2pct(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_pct: float = TOP_PCT,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the S5@Top2%-linear-weighted signal."""
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=int(HIGH_WINDOW * 1.6))).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)

    moneyflow = data_provider.read("moneyflow", request)
    panel = merge_required_features(
        panel, moneyflow, ["buy_lg_vol", "sell_lg_vol"], dataset_id="moneyflow",
    )

    factor_cols = {
        "f15_moneyflow": _compute_f15_moneyflow(panel),
        "f7_high_52w": _compute_f7_high_52w(panel),
        "f2_mom_10": _compute_horizon_momentum(panel, 10),
        "f1_mom_5": _compute_horizon_momentum(panel, 5),
        "f3_lowvol_20": _compute_f3_lowvol(panel),
    }
    for name, values in factor_cols.items():
        panel[f"{name}_rank"] = values.groupby(panel["trade_date"], group_keys=False).rank(pct=True)

    rank_cols = [f"{name}_rank" for name in factor_cols]
    panel["score"] = panel[rank_cols].mean(axis=1)

    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    panel = panel.dropna(subset=["score"])
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Vectorized top-pct selection (deliberately not groupby().apply(): with
    # this pandas version, an applied function that returns a same-shaped
    # subset silently drops the grouping column from the result).
    counts_per_date = panel.groupby("trade_date")["stock_code"].transform("count")
    n_keep = (counts_per_date * top_pct).round().clip(lower=1)
    rank_desc = panel.groupby("trade_date")["score"].rank(ascending=False, method="first")
    selected = panel[rank_desc <= n_keep].copy()
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)

    # Linear weighting: rank position within the selected set (1=best) maps
    # to a linearly decaying weight, normalized to sum to 1 per date.
    selected["_rank_in_selection"] = selected.groupby("trade_date")["score"].rank(
        ascending=False, method="first",
    )
    n_selected = selected.groupby("trade_date")["stock_code"].transform("count")
    linear_weight = (n_selected - selected["_rank_in_selection"] + 1).astype(float)
    selected["target_weight"] = linear_weight / linear_weight.groupby(selected["trade_date"]).transform("sum")
    selected = selected.drop(columns=["_rank_in_selection"])

    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "moneyflow"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "s5_top2pct_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:s5_top2pct",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "moneyflow_momentum_lowvol"
    signals["alpha_tag"] = "s5_top2pct_linear"
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = "extreme_concentration_top2pct;oos_2026_weakness_reported_by_source;no_independent_trial_census"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "s5_top2pct_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
