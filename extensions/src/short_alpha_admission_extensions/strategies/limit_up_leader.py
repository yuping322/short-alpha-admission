"""Limit-up board leader-following strategy (D-05 / D-06).

Ported from `jk2bt-main/strategies/02 连板龙头策略.txt` (wywy1995, D-05)
and `jk2bt-main/strategies/20 冲天炮最高板策略，收益惊呆了我.txt`
(jqz1226, D-06). Third member of the ``limit_up_ecology`` family
alongside ``limit_up_continuation.py`` (buys a bounded [1,2]-day board
band) and ``broken_board_reversal.py`` (buys names that just broke a
short board): this buys the **market-wide leader** -- whichever name(s)
hold the single highest consecutive board count that day, regardless of
how high that count is. This is a genuinely different selection
(unbounded max vs. a fixed low band) built on the same shared
``limit_up_ecology.py`` streak arithmetic.

=== Formula (frozen) ===

Using ``consecutive_limit_up_including_today`` (this project's
`limit_up_ecology.py`, already shared with `limit_up_continuation.py`):
on trade date t, restrict to names currently locked at limit-up, take
the market-wide maximum board height ``M_t``, and select every name at
exactly ``M_t`` (source: "board-streak table, take stocks at max
consecutive-board count"). Cap at 10 names, equal weight, hold 3 days.

Two cards share this one builder (same convention as
``cgo_disposition_v1`` / ``cgo_disposition_v1_d10``):

    limit_up_leader_v1        -- ungated (D-05)
    limit_up_leader_gated_v1  -- adds D-06's market-breadth gate:
                                  3-day OLS slope of the CSI1000
                                  benchmark close > 0, AND M_t > 2
                                  (source: "max board days > 2"; this
                                  project cannot directly reproduce the
                                  source's separate "market-wide
                                  limit-up count > 3" reading since only
                                  ``consecutive_limit_up_*`` per-name
                                  streaks are computed here -- M_t > 2 is
                                  the closest available proxy, disclosed).

=== What is NOT modeled ===

The source enters via a limit order at the day's open if still locked
(queue-join) or market order otherwise, and exits once the name is no
longer locked AND (held >=2 days OR already profitable) -- both are
intraday/path-dependent and not modeled. This port uses the project
standard T+1 VWAP entry and a fixed 3-day hold.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals
from .limit_up_ecology import consecutive_limit_up_including_today, is_limit_locked


STRATEGY_VERSION = "v1"

DEFAULT_TOP_N = 10
DEFAULT_HOLD_DAYS = 3
MARKET_GATE_WINDOW = 3
MIN_MARKET_MAX_BOARD = 2


def _three_point_slope(close: pd.Series) -> pd.Series:
    """Trailing 3-day OLS slope of an index close series (x = 0,1,2)."""
    x = np.array([0.0, 1.0, 2.0])
    x_mean = x.mean()
    ss_xx = float(np.sum((x - x_mean) ** 2))

    def _slope(y: np.ndarray) -> float:
        if np.any(np.isnan(y)):
            return np.nan
        y_mean = y.mean()
        ss_xy = float(np.sum((x - x_mean) * (y - y_mean)))
        return ss_xy / ss_xx

    return close.rolling(MARKET_GATE_WINDOW, min_periods=MARKET_GATE_WINDOW).apply(_slope, raw=True)


def build_limit_up_leader(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    require_market_gate: bool = False,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the limit-up leader-following signal.

    Parameters
    ----------
    require_market_gate : bool
        If True, additionally requires the D-06 market-breadth gate
        (3-day index uptrend AND market-wide max board height > 2).
        False (default) is the ungated D-05 reading.
    """
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=45)).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)

    limits = data_provider.read("stk_limit", request)
    if limits.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.merge(
        limits[["stock_code", "trade_date", "up_limit", "down_limit"]],
        on=["stock_code", "trade_date"], how="left",
    )

    panel["board_height"] = consecutive_limit_up_including_today(panel)
    locked_today = is_limit_locked(panel)

    market_gate_ok: pd.Series | None = None
    if require_market_gate:
        benchmark = data_provider.read("benchmark_csi1000", request)
        if benchmark.empty:
            return pd.DataFrame(), pd.DataFrame()
        benchmark = benchmark.sort_values("trade_date").reset_index(drop=True).copy()
        benchmark["trade_date"] = pd.to_datetime(benchmark["trade_date"])
        benchmark["index_slope_3d"] = _three_point_slope(pd.to_numeric(benchmark["close"], errors="coerce"))
        gate_dates = set(benchmark.loc[benchmark["index_slope_3d"] > 0, "trade_date"])

        market_max_board = (
            panel.loc[locked_today, ["trade_date", "board_height"]]
            .groupby("trade_date")["board_height"].max()
        )
        breadth_dates = set(market_max_board.index[market_max_board > MIN_MARKET_MAX_BOARD])
        pass_dates = gate_dates & breadth_dates
        market_gate_ok = panel["trade_date"].isin(pass_dates)

    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    locked_today = locked_today.reindex(panel.index)
    locked_panel = panel[locked_today.fillna(False)].copy()
    if locked_panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    daily_max = locked_panel.groupby("trade_date")["board_height"].transform("max")
    is_leader = locked_panel["board_height"] >= daily_max
    selected = locked_panel[is_leader].copy()
    if require_market_gate and market_gate_ok is not None:
        gate_mask = market_gate_ok.reindex(selected.index).fillna(False)
        selected = selected[gate_mask].copy()
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected["score"] = selected["board_height"].astype(float)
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

    strategy_id = "limit_up_leader_gated_v1" if require_market_gate else "limit_up_leader_v1"
    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "stk_limit"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        strategy_id, STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:limit_up_leader",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "limit_up_ecology"
    signals["alpha_tag"] = "limit_up_leader"
    signals["capacity_tag"] = "small"
    defect_tags = ["no_auction_or_minute_data", "queue_join_fill_not_modeled", "path_dependent_exit_not_modeled", "no_trial_census"]
    if require_market_gate:
        defect_tags.append("market_wide_limit_up_count_gate_approximated_via_max_board_height")
    signals["defect_tags"] = ";".join(defect_tags)

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = strategy_id
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
