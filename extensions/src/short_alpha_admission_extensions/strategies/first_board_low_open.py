"""First-board low-open gap entry strategy (D-01).

Ported from `jk2bt-main/strategies/78 首板低开策略-终极版 最大回撤15%，年化50%.txt`
(蓝猫量化). Distinct alpha source from ``limit_up_continuation.py`` /
``broken_board_reversal.py`` (which trade the multi-day board streak
itself): this trades the *next-morning gap* after a strong prior-day
move, betting the initial dip gets bought.

=== Formula (frozen) ===

Universe: CSI1000 domain (substituting the source's SSE+SZSE Composite
union, per this registry's standing CSI1000-domain caveat). Two
parallel pools, both requiring no limit-up two trading days prior
(``day t-2`` not locked) and a 15-day/30-day range position (as of
``close_{t-1}``) of ``<=0.3`` / ``<=0.5`` respectively:

    Pool A (weak-limit chase):
        4 <= pct_change_{t-1} <= 6           (yesterday's return, percent)
        close_{t-1} > 2.5
        0 <= (open_t / close_{t-1} - 1) * 100 <= 1     (flat-to-slightly-up open)

    Pool B (true first-board low-open):
        9 <= pct_change_{t-1} <= 22            (yesterday was an actual board)
        -4 <= (open_t / close_{t-1} - 1) * 100 <= -3   (gap down after the board)

Score: ``-relative_position_15d`` (names sitting lower in their 15-day
range are preferred among eligible names), capped at Top 20 (the source
does not declare an explicit position cap; 20 is this project's disclosed
capacity cap, not a source parameter). Equal weight, hold 1 day (the
source exits same-day at 11:25/14:30 -- see below).

=== What is NOT modeled ===

The source is a genuine same-day strategy (decide at 09:30 using
today's own open, exit by 14:30 the same day). This project's execution
layer only offers T+1 entry (``next_vwap``) for every registered
strategy, so this port necessarily shifts the trade a day later than
the source intends -- disclosed as a defect tag, not hidden. The
source's intraday profit-taking (11:25) and risk exits (yesterday
limit-down, loss <= -4%) are not modeled; a fixed 1-day hold substitutes.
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
from .limit_up_ecology import is_limit_locked


STRATEGY_VERSION = "v1"

DEFAULT_TOP_N = 20
DEFAULT_HOLD_DAYS = 1
POOL_A_RET_MIN, POOL_A_RET_MAX = 4.0, 6.0
POOL_A_MIN_CLOSE = 2.5
POOL_A_GAP_MIN, POOL_A_GAP_MAX = 0.0, 1.0
POOL_B_RET_MIN, POOL_B_RET_MAX = 9.0, 22.0
POOL_B_GAP_MIN, POOL_B_GAP_MAX = -4.0, -3.0
REL_POS_WINDOW_SHORT = 15
REL_POS_WINDOW_LONG = 30
REL_POS_SHORT_MAX = 0.3
REL_POS_LONG_MAX = 0.5


def _relative_position(panel: pd.DataFrame, window: int) -> pd.Series:
    """(close_{t-1} - low_N_{t-1}) / (high_N_{t-1} - low_N_{t-1}), as of yesterday."""
    high_n = panel.groupby("stock_code", group_keys=False)["high"].transform(
        lambda x: x.rolling(window, min_periods=window).max(),
    ).groupby(panel["stock_code"], group_keys=False).shift(1)
    low_n = panel.groupby("stock_code", group_keys=False)["low"].transform(
        lambda x: x.rolling(window, min_periods=window).min(),
    ).groupby(panel["stock_code"], group_keys=False).shift(1)
    close_yst = panel.groupby("stock_code", group_keys=False)["close"].shift(1)
    span = (high_n - low_n).replace(0.0, np.nan)
    return (close_yst - low_n) / span


def build_first_board_low_open(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the first-board low-open gap entry signal."""
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=60)).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    if "pct_change" not in panel.columns:
        panel["pct_change"] = panel.groupby("stock_code", group_keys=False)["close"].transform(
            lambda x: x.pct_change() * 100.0,
        )

    limits = data_provider.read("stk_limit", request)
    panel = merge_required_features(
        panel, limits, ["up_limit", "down_limit"], dataset_id="stk_limit",
    )

    locked = is_limit_locked(panel)
    # NOTE: shifting a bool Series upcasts it to float64 (NaN needs a float
    # slot), so `.fillna(False)` alone leaves non-null entries as 1.0/0.0
    # rather than True/False -- inverting that with `~` silently inverts
    # the wrong thing. Force back to bool explicitly before inverting.
    locked_2d_prior = panel.groupby("stock_code", group_keys=False).apply(
        lambda g: locked.loc[g.index].shift(2), include_groups=False,
    ).reset_index(level=0, drop=True).fillna(False).astype(bool)
    panel["no_limit_up_2d_prior"] = ~locked_2d_prior

    panel["ret_yesterday"] = panel.groupby("stock_code", group_keys=False)["pct_change"].shift(1)
    panel["close_yesterday"] = panel.groupby("stock_code", group_keys=False)["close"].shift(1)
    panel["open_gap_pct"] = (panel["open"] / panel["close_yesterday"] - 1.0) * 100.0

    panel["rel_pos_15"] = _relative_position(panel, REL_POS_WINDOW_SHORT)
    panel["rel_pos_30"] = _relative_position(panel, REL_POS_WINDOW_LONG)

    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    range_ok = (panel["rel_pos_15"] <= REL_POS_SHORT_MAX) & (panel["rel_pos_30"] <= REL_POS_LONG_MAX)
    base_ok = panel["no_limit_up_2d_prior"] & range_ok

    pool_a = (
        base_ok
        & panel["ret_yesterday"].between(POOL_A_RET_MIN, POOL_A_RET_MAX)
        & (panel["close_yesterday"] > POOL_A_MIN_CLOSE)
        & panel["open_gap_pct"].between(POOL_A_GAP_MIN, POOL_A_GAP_MAX)
    )
    pool_b = (
        base_ok
        & panel["ret_yesterday"].between(POOL_B_RET_MIN, POOL_B_RET_MAX)
        & panel["open_gap_pct"].between(POOL_B_GAP_MIN, POOL_B_GAP_MAX)
    )
    eligible = pool_a | pool_b
    selected = panel[eligible.fillna(False)].copy()
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected["pool_tag"] = np.where(pool_a.loc[selected.index], "pool_a_weak_chase", "pool_b_first_board")
    selected["score"] = -selected["rel_pos_15"]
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
        ["stock_daily", "stk_limit"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "first_board_low_open_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:first_board_low_open",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "first_board_gap"
    signals["alpha_tag"] = "first_board_low_open"
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = "same_day_source_shifted_to_t_plus_1;intraday_exit_not_modeled;csi1000_not_sse_szse;no_trial_census"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "first_board_low_open_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
