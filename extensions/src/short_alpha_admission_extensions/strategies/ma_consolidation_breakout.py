"""MA-consolidation + 30-day-high breakout trend strategy (T-01).

Ported from `jk2bt-main/strategies/41 均线黏合，突破前三十个交易日最高点选股法.txt`
(fireflytxy). This is the first genuine trend/breakout representative in
this registry distinct from ``e5c`` -- e5c is an embedded cross-sectional
factor model, this is a simple, fully-disclosed technical breakout
system, intended as a robustness check on whether the trend-cluster gap
identified in this project's strategy audit is an e5c-specific weakness
or a genuine absence of trend alpha in this data.

=== Formula (frozen) ===

Universe: CSI1000 domain (substituting the source's SSE Composite +
中小板综(399106) union, per this registry's standing CSI1000-domain
caveat), ``circ_mv_cny`` and a positive PE proxy applied as floors.

On trade date t, a name is eligible if ALL hold:

    (high_30d - low_30d) / close_t < 0.2                (narrow range)
    close_t > high_30d.shift(1)                          (fresh breakout)
    ma13_t > ma34_t > ma55_t                             (bullish stack)
    close_t >= open_t                                    (green candle)
    |ma13_{t-10} - ma34_{t-10}| / ma13_{t-10} <= 0.03     (consolidated
    |ma34_{t-10} - ma55_{t-10}| / ma34_{t-10} <= 0.03      10 days ago)
    |ma13_{t-19} - ma34_{t-19}| / ma13_{t-19} <= 0.03     (and still
    |ma34_{t-19} - ma55_{t-19}| / ma34_{t-19} <= 0.03      19 days ago)

Score/tiebreak: ``circ_mv_cny`` descending (source sorts candidates by
market cap descending before capping at 6 positions). Top 6, equal
weight, hold 10 days.

=== What is NOT modeled ===

- Source window-labelling is ambiguous between "30 trading days" (the
  title) and a shorter window observed in one excerpt during source
  review; this port uses a single consistent 30-day window for both the
  range-compression and breakout legs, which is a disclosed
  interpretation, not a byte-for-byte guarantee.
- The source's path-dependent exit (close < MA13 for 3 consecutive
  days) and 30-day rebuy cooldown are not modeled -- this project's
  window strategies use a fixed hold_days and T+1 VWAP entry.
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

DEFAULT_TOP_N = 6
DEFAULT_HOLD_DAYS = 10
RANGE_WINDOW = 30
RANGE_COMPRESSION_MAX = 0.2
MA_SHORT = 13
MA_MID = 34
MA_LONG = 55
CONSOLIDATION_LAG_1 = 10
CONSOLIDATION_LAG_2 = 19
CONSOLIDATION_TOLERANCE = 0.03


def _rolling_high_low(panel: pd.DataFrame, window: int) -> tuple[pd.Series, pd.Series]:
    high = panel.groupby("stock_code", group_keys=False)["high"].transform(
        lambda x: x.rolling(window, min_periods=window).max(),
    )
    low = panel.groupby("stock_code", group_keys=False)["low"].transform(
        lambda x: x.rolling(window, min_periods=window).min(),
    )
    return high, low


def _ma(panel: pd.DataFrame, window: int) -> pd.Series:
    return panel.groupby("stock_code", group_keys=False)["close"].transform(
        lambda x: x.rolling(window, min_periods=window).mean(),
    )


def _consolidated_at_lag(panel: pd.DataFrame, ma13: pd.Series, ma34: pd.Series, ma55: pd.Series, lag: int) -> pd.Series:
    ma13_lag = panel.groupby("stock_code", group_keys=False).apply(
        lambda g: ma13.loc[g.index].shift(lag), include_groups=False,
    ).reset_index(level=0, drop=True)
    ma34_lag = panel.groupby("stock_code", group_keys=False).apply(
        lambda g: ma34.loc[g.index].shift(lag), include_groups=False,
    ).reset_index(level=0, drop=True)
    ma55_lag = panel.groupby("stock_code", group_keys=False).apply(
        lambda g: ma55.loc[g.index].shift(lag), include_groups=False,
    ).reset_index(level=0, drop=True)
    gap_13_34 = (ma13_lag - ma34_lag).abs() / ma13_lag.replace(0.0, np.nan)
    gap_34_55 = (ma34_lag - ma55_lag).abs() / ma34_lag.replace(0.0, np.nan)
    return (gap_13_34 <= CONSOLIDATION_TOLERANCE) & (gap_34_55 <= CONSOLIDATION_TOLERANCE)


def build_ma_consolidation_breakout(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the MA-consolidation + 30-day-high breakout signal."""
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=120)).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)

    db = data_provider.read("daily_basic", request)
    panel = merge_required_features(
        panel, db, ["circ_mv_cny", "pe"], dataset_id="daily_basic",
        coverage="available",
    )

    high30, low30 = _rolling_high_low(panel, RANGE_WINDOW)
    panel["high30"] = high30
    panel["low30"] = low30
    panel["prev_high30"] = panel.groupby("stock_code", group_keys=False)["high30"].shift(1)

    ma13 = _ma(panel, MA_SHORT)
    ma34 = _ma(panel, MA_MID)
    ma55 = _ma(panel, MA_LONG)
    panel["ma13"] = ma13
    panel["ma34"] = ma34
    panel["ma55"] = ma55

    consolidated_lag1 = _consolidated_at_lag(panel, ma13, ma34, ma55, CONSOLIDATION_LAG_1)
    consolidated_lag2 = _consolidated_at_lag(panel, ma13, ma34, ma55, CONSOLIDATION_LAG_2)

    range_compressed = (panel["high30"] - panel["low30"]) / panel["close"].replace(0.0, np.nan) < RANGE_COMPRESSION_MAX
    breakout = panel["close"] > panel["prev_high30"]
    bullish_stack = (panel["ma13"] > panel["ma34"]) & (panel["ma34"] > panel["ma55"])
    green_candle = panel["close"] >= panel["open"]

    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    eligible = (
        range_compressed.reindex(panel.index).fillna(False)
        & breakout.reindex(panel.index).fillna(False)
        & bullish_stack.reindex(panel.index).fillna(False)
        & green_candle.reindex(panel.index).fillna(False)
        & consolidated_lag1.reindex(panel.index).fillna(False)
        & consolidated_lag2.reindex(panel.index).fillna(False)
        & (panel["circ_mv_cny"].fillna(0) > 0)
        & (panel["pe"].fillna(0) > 0)
    )
    selected = panel[eligible].copy()
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected["score"] = pd.to_numeric(selected["circ_mv_cny"], errors="coerce")
    selected = (
        selected.sort_values(["trade_date", "score"], ascending=[True, False])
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
        "ma_consolidation_breakout_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:ma_consolidation_breakout",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "trend_breakout"
    signals["alpha_tag"] = "ma_consolidation_breakout"
    signals["capacity_tag"] = "medium"
    signals["defect_tags"] = "window_ambiguity_disclosed;path_dependent_exit_not_modeled;csi1000_not_sse_sme;no_trial_census"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "ma_consolidation_breakout_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
