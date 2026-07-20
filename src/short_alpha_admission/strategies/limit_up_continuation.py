"""Limit-up ecology continuation strategy.

Representative of the "涨停生态延续/炸板反转" candidate family flagged as
P0 in `NEXT_STAGE_BLUEPRINT.md` §2.2 (limit-up-board continuation and
broken-board reversal, driven by consecutive-board height and board
tradability rather than a single-day event). This module implements
only the continuation half; broken-board reversal is intentionally out
of scope for v1 (see defect tags) because distinguishing a genuine
broken-board reversal from a failed continuation needs intraday/auction
data this project does not have.

=== Formula (frozen) ===

For each stock, using only ``stock_daily`` + ``stk_limit``:

    limit_up_flag_t   = close_t == up_limit_t (within a small tolerance)
    consecutive_t     = count of consecutive True limit_up_flag ending at t-1
                        (i.e. the board height as of yesterday's close --
                        never uses today's own flag, so this is a valid
                        T-1-known selection input)

Eligible universe on day t: ``consecutive_t in {1, 2}`` -- the
`RESEARCH_EVIDENCE_MEMO_20260718.md` LHB findings show tradability and
fill quality degrade sharply at higher board heights (tradeability=C
tier), so this project does not bet on extended streaks (>=3) without
further evidence. Score is the board height itself (2 preferred over
1, i.e. a name that has *proven* one day of follow-through is scored
higher than a fresh single-day board), equal weight, hold 3 days.

=== What is NOT claimed ===

- No auction, intraday, or minute-bar data is used, so whether a stock
  can actually be entered at T+1 VWAP after a limit-up close is
  unverified here -- this project's existing LHB fill-rate findings
  (~89% average fill on can_enter=True names, but negative net PnL)
  are the closest available evidence and this strategy inherits the
  same caveat.
- Broken-board reversal is not implemented; this is continuation only.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from ..market_data import DataRequest
from ..market_data.provider import MarketDataProvider
from ..schema import normalise_signals


STRATEGY_VERSION = "v1"

DEFAULT_HOLD_DAYS = 3
MIN_STREAK = 1
MAX_STREAK = 2
LIMIT_TOLERANCE = 1e-6


def _consecutive_limit_up_as_of_yesterday(panel: pd.DataFrame) -> pd.Series:
    """Board height using only limit_up_flag values through t-1 (T-1-known)."""
    is_limit = panel["close"].sub(panel["up_limit"]).abs().lt(LIMIT_TOLERANCE)
    is_limit = is_limit.where(panel["up_limit"].notna(), False)

    def _streak_shifted(flags: pd.Series) -> pd.Series:
        prior = flags.shift(1).fillna(False)
        streak = np.zeros(len(prior), dtype=int)
        run = 0
        for i, was_limit in enumerate(prior.to_numpy()):
            run = run + 1 if was_limit else 0
            streak[i] = run
        return pd.Series(streak, index=flags.index)

    return is_limit.groupby(panel["stock_code"], group_keys=False).apply(_streak_shifted)


def build_limit_up_continuation(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the limit-up-board continuation signal."""
    codes = data_provider.universe(pool, as_of=end or start)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=30)).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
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

    panel["board_height"] = _consecutive_limit_up_as_of_yesterday(panel)
    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Exclude names currently locked at limit-up (unenterable today) and
    # names outside the eligible streak band.
    locked_today = panel["close"].sub(panel["up_limit"]).abs().lt(LIMIT_TOLERANCE)
    eligible = panel["board_height"].between(MIN_STREAK, MAX_STREAK) & ~locked_today.fillna(False)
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
        "limit_up_continuation_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:limit_up_continuation",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "limit_up_ecology"
    signals["alpha_tag"] = "limit_up_continuation"
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = "no_auction_or_minute_data;fill_quality_unverified;broken_board_reversal_not_implemented;no_trial_census"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "limit_up_continuation_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
