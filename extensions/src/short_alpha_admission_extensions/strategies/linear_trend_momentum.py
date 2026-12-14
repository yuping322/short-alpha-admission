"""Linear-regression trend-quality momentum strategy (T-02).

Ported from `jk2bt-main/strategies/15 2020年 267%年化 13%回撤 上涨趋势策略修改版.txt`
(苦咖啡). Second trend-cluster representative alongside
``ma_consolidation_breakout.py`` (T-01) -- deliberately a different
mechanism (continuous trend-quality ranking via regression fit, weekly
rebalance, concentrated Top-2) rather than a discrete breakout event, so
this project can distinguish "the trend cluster has no alpha here" from
"this one trend formula has no alpha here".

=== Formula (frozen) ===

Universe: CSI1000 domain (substituting the source's HS300 constituents,
per this registry's standing CSI1000-domain caveat). Filters:

    high_30d / close_t < 1.1                              (not extended)
    close_t < 500                                          (price ceiling)
    mean(volume, 7d) / mean(volume, 180d) <= 1.5           (no volume spike)

Trend fit: ordinary least squares of ``close`` on a 0..119 time index
over the trailing 120 trading days, giving slope ``a1``, intercept
``b``, and R². Eligible if:

    a1 / b > 0.005   AND   R2 > 0.8

Score (used for weekly Top-2 selection): ``a1 / b`` descending -- the
same normalised-slope metric the source uses as its eligibility
threshold. Weekly rebalance (first trading day of each ISO week, using
the shared strategy scheduling primitive), hold
5 days (D5 rolling accounting, matching this registry's other window
strategies -- the source's own hold length is implicit in its
"drops out of the ranked list" exit and not directly portable).

=== What is NOT modeled ===

The source's exit ("sell when it drops out of the ranked list") is a
path-dependent, rank-continuity rule; this port uses a fixed hold_days
substitute, consistent with every other window strategy in this
registry. The rolling OLS is computed with an explicit per-stock loop
(same style as ``cgo_disposition.py``'s reference-price computation)
rather than a vectorized rolling regression, so it may be slow at full
CSI1000-scale over a multi-year window -- flagged as a defect tag, not
a correctness concern for the formula itself.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals

from .strategy_utils import weekly_rebalance_mask


STRATEGY_VERSION = "v1"

DEFAULT_TOP_N = 2
DEFAULT_HOLD_DAYS = 5
TREND_WINDOW = 120
HIGH_WINDOW = 30
EXTENDED_RATIO_MAX = 1.1
PRICE_CEILING = 500.0
SHORT_VOL_WINDOW = 7
LONG_VOL_WINDOW = 180
VOLUME_SPIKE_MAX = 1.5
SLOPE_INTERCEPT_RATIO_MIN = 0.005
R2_MIN = 0.8


def _ols_trend_stats(panel: pd.DataFrame, window: int = TREND_WINDOW) -> pd.DataFrame:
    """Per-stock trailing-window OLS of close on a 0..window-1 time index."""
    x = np.arange(window, dtype=float)
    x_mean = x.mean()
    ss_xx = float(np.sum((x - x_mean) ** 2))

    def _for_stock(close_vals: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        n = len(close_vals)
        slope = np.full(n, np.nan)
        intercept = np.full(n, np.nan)
        r2 = np.full(n, np.nan)
        for t in range(window - 1, n):
            y = close_vals[t - window + 1: t + 1]
            if np.any(np.isnan(y)):
                continue
            y_mean = y.mean()
            ss_xy = float(np.sum((x - x_mean) * (y - y_mean)))
            s = ss_xy / ss_xx
            b = y_mean - s * x_mean
            y_pred = s * x + b
            ss_res = float(np.sum((y - y_pred) ** 2))
            ss_tot = float(np.sum((y - y_mean) ** 2))
            slope[t] = s
            intercept[t] = b
            r2[t] = 1.0 - ss_res / ss_tot if ss_tot > 1e-12 else 0.0
        return slope, intercept, r2

    slopes = pd.Series(np.nan, index=panel.index)
    intercepts = pd.Series(np.nan, index=panel.index)
    r2s = pd.Series(np.nan, index=panel.index)
    price_col = "adj_close" if "adj_close" in panel.columns else "close"
    for _, group_idx in panel.groupby("stock_code", sort=False).groups.items():
        order = panel.loc[group_idx].sort_values("trade_date").index
        s, b, r2 = _for_stock(pd.to_numeric(panel.loc[order, price_col], errors="coerce").to_numpy())
        slopes.loc[order] = s
        intercepts.loc[order] = b
        r2s.loc[order] = r2
    return pd.DataFrame({"trend_slope": slopes, "trend_intercept": intercepts, "trend_r2": r2s})


def build_linear_trend_momentum(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the linear-regression trend-quality momentum signal."""
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (
        pd.Timestamp(start) - pd.Timedelta(days=int(max(TREND_WINDOW, LONG_VOL_WINDOW) * 1.6))
    ).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    from .factor_utils import attach_adjusted_close

    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    panel = attach_adjusted_close(panel)
    adj_ratio = panel["adj_close"] / pd.to_numeric(panel["close"], errors="coerce").replace(0.0, np.nan)
    panel["_adj_high"] = pd.to_numeric(panel["high"], errors="coerce") * adj_ratio.fillna(1.0)

    panel["high30"] = panel.groupby("stock_code", group_keys=False)["_adj_high"].transform(
        lambda x: x.rolling(HIGH_WINDOW, min_periods=HIGH_WINDOW).max(),
    )
    panel["vol_short"] = panel.groupby("stock_code", group_keys=False)["volume_shares"].transform(
        lambda x: x.rolling(SHORT_VOL_WINDOW, min_periods=SHORT_VOL_WINDOW).mean(),
    )
    panel["vol_long"] = panel.groupby("stock_code", group_keys=False)["volume_shares"].transform(
        lambda x: x.rolling(LONG_VOL_WINDOW, min_periods=LONG_VOL_WINDOW).mean(),
    )

    trend = _ols_trend_stats(panel, TREND_WINDOW)
    panel = pd.concat([panel, trend], axis=1)
    panel["slope_intercept_ratio"] = panel["trend_slope"] / panel["trend_intercept"].replace(0.0, np.nan)

    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    not_extended = panel["high30"] / panel["adj_close"].replace(0.0, np.nan) < EXTENDED_RATIO_MAX
    price_ok = pd.to_numeric(panel["close"], errors="coerce") < PRICE_CEILING
    volume_ratio = panel["vol_short"] / panel["vol_long"].replace(0.0, np.nan)
    no_volume_spike = volume_ratio <= VOLUME_SPIKE_MAX
    trend_ok = (panel["slope_intercept_ratio"] > SLOPE_INTERCEPT_RATIO_MIN) & (panel["trend_r2"] > R2_MIN)

    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    eligible = (
        not_extended.reindex(panel.index).fillna(False)
        & price_ok.reindex(panel.index).fillna(False)
        & no_volume_spike.reindex(panel.index).fillna(False)
        & trend_ok.reindex(panel.index).fillna(False)
    )
    panel = panel[eligible].copy()
    from .factor_utils import filter_tradable_pit

    panel = filter_tradable_pit(panel, data_provider, start, end)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    rebalance_mask = weekly_rebalance_mask(panel["trade_date"])
    panel = panel[rebalance_mask].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    panel["score"] = panel["slope_intercept_ratio"]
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
        ["stock_daily"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "linear_trend_momentum_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:linear_trend_momentum",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "trend_breakout"
    signals["alpha_tag"] = "linear_trend_momentum"
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = "rolling_ols_not_vectorized_may_be_slow_at_scale;path_dependent_exit_not_modeled;csi1000_not_hs300;no_trial_census"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "linear_trend_momentum_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
