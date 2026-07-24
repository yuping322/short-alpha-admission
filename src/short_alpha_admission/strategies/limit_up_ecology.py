"""Shared limit-up-board mechanics for the limit-up-ecology strategy family.

Two distinct, independently-registered strategies build on these
helpers with opposite economic bets:

  - ``limit_up_continuation.py``: buy stocks *currently* on a short
    (1-2 day) board, betting the board continues.
  - ``broken_board_reversal.py``: buy stocks that *were* on a short
    board through yesterday but are no longer locked today, betting
    on a post-break rebound.

Keeping the streak arithmetic in one place avoids the two strategies
silently drifting to different board-height definitions.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

LIMIT_TOLERANCE = 1e-6


def is_limit_locked(panel: pd.DataFrame) -> pd.Series:
    """True where close == up_limit (within tolerance) on that row's own day."""
    locked = panel["close"].sub(panel["up_limit"]).abs().lt(LIMIT_TOLERANCE)
    return locked.where(panel["up_limit"].notna(), False)


def consecutive_limit_up_as_of_yesterday(panel: pd.DataFrame) -> pd.Series:
    """Board height using only limit_up_flag values through t-1 (T-1-known).

    Never counts today's own flag -- this is a valid T-1-known selection
    input for both continuation and reversal.
    """
    is_limit = is_limit_locked(panel)

    def _streak_shifted(flags: pd.Series) -> pd.Series:
        prior = flags.shift(1).fillna(False)
        streak = np.zeros(len(prior), dtype=int)
        run = 0
        for i, was_limit in enumerate(prior.to_numpy()):
            run = run + 1 if was_limit else 0
            streak[i] = run
        return pd.Series(streak, index=flags.index)

    return is_limit.groupby(panel["stock_code"], group_keys=False).apply(_streak_shifted)


def consecutive_limit_up_including_today(panel: pd.DataFrame) -> pd.Series:
    """Board height including today -- 0 if not locked today, else yesterday's
    streak + 1. This is the input a genuine continuation bet needs (you can
    only "continue" a board you are actually still on)."""
    as_of_yesterday = consecutive_limit_up_as_of_yesterday(panel)
    locked_today = is_limit_locked(panel)
    return np.where(locked_today, as_of_yesterday + 1, 0)
