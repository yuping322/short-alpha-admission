"""Broken-board reversal strategy.

Representative of the "炸板反转" half of the P0 candidate family
flagged in `NEXT_STAGE_BLUEPRINT.md` §2.2. The sibling strategy
`limit_up_continuation.py` implements the opposite bet (still-on-board
continuation); the two share `limit_up_ecology.py`'s streak arithmetic
but select disjoint, economically opposite universes.

=== Formula (frozen) ===

Using only ``stock_daily`` + ``stk_limit``:

    board_height_as_of_yesterday_t  = consecutive limit-up streak
                                       ending at t-1 (never uses t's
                                       own flag)

Eligible universe on day t: had a short board (``board_height_as_of_yesterday_t``
in {1, 2}) through yesterday's close, AND is **not** locked at limit
today (the board broke, or the run simply did not continue). Score is
the (now-broken) board height, equal weight, hold 3 days -- a bet that
a short board's break is followed by a rebound/re-attempt rather than
sustained selling.

=== Relationship to limit_up_continuation_v1 ===

These two strategies are selection-disjoint by construction on any
given day (one requires locked-today, the other requires
not-locked-today for the same board-height-as-of-yesterday condition),
so they can never double-count the same name on the same signal date.

=== What is NOT claimed ===

- No auction, intraday, or minute-bar data is used, so whether the
  break happened at the open (gap-down) or intraday (failed defense)
  is unverified here -- these two failure modes likely have very
  different forward returns and this v1 does not distinguish them.
- No prior backtest evidence exists anywhere for this exact
  construction; this admission run is the first test.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals
from .limit_up_ecology import consecutive_limit_up_as_of_yesterday, is_limit_locked


STRATEGY_VERSION = "v1"

DEFAULT_HOLD_DAYS = 3
MIN_STREAK = 1
MAX_STREAK = 2


def build_broken_board_reversal(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the broken-board-reversal signal."""
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=30)).strftime("%Y-%m-%d")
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

    panel["board_height"] = consecutive_limit_up_as_of_yesterday(panel)
    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    locked_today = is_limit_locked(panel)
    eligible = ~locked_today.fillna(False) & panel["board_height"].between(MIN_STREAK, MAX_STREAK)
    selected = panel[eligible].copy()
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected["score"] = selected["board_height"].astype(float)
    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = 1.0 / selected.groupby("trade_date")["stock_code"].transform("count")

    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "stk_limit"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "broken_board_reversal_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:broken_board_reversal",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "limit_up_ecology"
    signals["alpha_tag"] = "broken_board_reversal"
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = "no_auction_or_minute_data;gap_vs_intraday_break_not_distinguished;fill_quality_unverified;no_trial_census"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "broken_board_reversal_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
