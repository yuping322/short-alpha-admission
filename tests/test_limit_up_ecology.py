"""Tests for the shared limit-up-board streak arithmetic (limit_up_ecology.py).

Both limit_up_continuation.py and broken_board_reversal.py depend on
these helpers producing correct, T-1-known streak values -- a bug here
would silently corrupt both strategies' eligible universes.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from short_alpha_admission_extensions.strategies.limit_up_ecology import (
    is_limit_locked,
    consecutive_limit_up_as_of_yesterday,
    consecutive_limit_up_including_today,
)


class TestIsLimitLocked:
    def test_locked_when_close_equals_up_limit(self):
        panel = pd.DataFrame({"close": [11.0, 10.5], "up_limit": [11.0, 11.0]})
        result = is_limit_locked(panel)
        assert result.tolist() == [True, False]

    def test_missing_up_limit_treated_as_not_locked(self):
        panel = pd.DataFrame({"close": [11.0], "up_limit": [np.nan]})
        result = is_limit_locked(panel)
        assert result.tolist() == [False]


class TestConsecutiveAsOfYesterday:
    def test_never_uses_todays_own_flag(self):
        """A stock at limit-up on day 0 should show board_height=0 on day 0
        itself (T-1-known), and board_height=1 on day 1 (yesterday's board)."""
        panel = pd.DataFrame({
            "stock_code": ["a", "a", "a"],
            "trade_date": pd.bdate_range("2024-01-01", periods=3),
            "close": [11.0, 12.1, 13.31],
            "up_limit": [11.0, 12.1, 13.31],  # locked at limit every day
        })
        streak = consecutive_limit_up_as_of_yesterday(panel)
        assert streak.iloc[0] == 0
        assert streak.iloc[1] == 1
        assert streak.iloc[2] == 2

    def test_streak_resets_after_non_limit_day(self):
        panel = pd.DataFrame({
            "stock_code": ["a"] * 4,
            "trade_date": pd.bdate_range("2024-01-01", periods=4),
            "close": [11.0, 12.1, 10.0, 10.0],
            "up_limit": [11.0, 12.1, 12.1, 11.0],
        })
        streak = consecutive_limit_up_as_of_yesterday(panel)
        assert streak.tolist() == [0, 1, 2, 0]

    def test_multi_stock_streaks_independent(self):
        panel = pd.DataFrame({
            "stock_code": ["a", "a", "b", "b"],
            "trade_date": list(pd.bdate_range("2024-01-01", periods=2)) * 2,
            "close": [11.0, 12.1, 20.0, 20.0],
            "up_limit": [11.0, 12.1, 22.0, 22.0],
        })
        panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
        streak = consecutive_limit_up_as_of_yesterday(panel)
        a_streak = streak[panel["stock_code"] == "a"].tolist()
        b_streak = streak[panel["stock_code"] == "b"].tolist()
        assert a_streak == [0, 1]
        assert b_streak == [0, 0]


class TestConsecutiveIncludingToday:
    def test_zero_when_not_locked_today_regardless_of_yesterday(self):
        panel = pd.DataFrame({
            "stock_code": ["a", "a"],
            "trade_date": pd.bdate_range("2024-01-01", periods=2),
            "close": [11.0, 10.0],
            "up_limit": [11.0, 12.0],
        })
        result = consecutive_limit_up_including_today(panel)
        assert result.tolist() == [1, 0]

    def test_increments_while_locked(self):
        panel = pd.DataFrame({
            "stock_code": ["a", "a", "a"],
            "trade_date": pd.bdate_range("2024-01-01", periods=3),
            "close": [11.0, 12.1, 13.31],
            "up_limit": [11.0, 12.1, 13.31],
        })
        result = consecutive_limit_up_including_today(panel)
        assert result.tolist() == [1, 2, 3]

    def test_disjoint_from_as_of_yesterday_eligibility_bands(self):
        """The two strategies' eligibility conditions must never both be
        true for the same row: continuation requires locked-today,
        reversal requires not-locked-today, for the same as-of-yesterday
        streak value."""
        panel = pd.DataFrame({
            "stock_code": ["a"] * 5,
            "trade_date": pd.bdate_range("2024-01-01", periods=5),
            "close": [11.0, 12.1, 12.1, 12.1, 12.1],
            "up_limit": [11.0, 12.1, 12.1, 13.0, 13.0],
        })
        as_of_yesterday = consecutive_limit_up_as_of_yesterday(panel)
        locked_today = is_limit_locked(panel)
        continuation_eligible = locked_today & consecutive_limit_up_including_today(panel).__ge__(1)
        reversal_eligible = ~locked_today.fillna(False) & as_of_yesterday.between(1, 2)
        assert not (continuation_eligible & reversal_eligible).any()
