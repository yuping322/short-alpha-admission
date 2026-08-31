from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.review.overlap import drawdown_overlap, pnl_overlap


def _calendarized_pair(
    left_active_returns: list[float],
    right_active_returns: list[float],
    *,
    inactive_days: int = 100,
) -> pd.DataFrame:
    dates = pd.date_range("2025-01-01", periods=inactive_days + len(left_active_returns), freq="B")
    rows = []
    for strategy_id, active_returns in (
        ("left", left_active_returns),
        ("right", right_active_returns),
    ):
        returns = [0.0] * inactive_days + active_returns
        positions = [0] * inactive_days + [1] * len(active_returns)
        rows.extend(
            {
                "trade_date": date,
                "strategy_id": strategy_id,
                "net_return": net_return,
                "active_positions": active_positions,
            }
            for date, net_return, active_positions in zip(dates, returns, positions)
        )
    return pd.DataFrame(rows)


def _pair_value(board: pd.DataFrame, column: str) -> float:
    row = board[
        board["left_strategy_id"].eq("left")
        & board["right_strategy_id"].eq("right")
    ].iloc[0]
    return float(row[column])


def test_pnl_and_family_correlations_ignore_jointly_inactive_days() -> None:
    left_returns = [0.01, 0.02, 0.03, 0.04]
    right_returns = [0.04, 0.03, 0.02, 0.01]
    daily = _calendarized_pair(left_returns, right_returns)
    cards = [
        {"strategy_id": "left", "evidence": {"experiment_family": "family"}},
        {"strategy_id": "right", "evidence": {"experiment_family": "family"}},
    ]

    board = pnl_overlap(daily, cards=cards)
    expected = float(pd.Series(left_returns).corr(pd.Series(right_returns)))

    assert _pair_value(board, "pnl_corr") == pytest.approx(expected)
    assert _pair_value(board, "both_active_corr") == pytest.approx(expected)
    assert _pair_value(board, "family_variant_corr") == pytest.approx(expected)
    # The former full-calendar calculation is materially biased upward by the
    # 100 shared zero-return days and would report a positive correlation.
    assert np.corrcoef([0.0] * 100 + left_returns, [0.0] * 100 + right_returns)[0, 1] > 0.6


def test_active_zero_return_is_kept_when_positions_are_present() -> None:
    left_returns = [0.0, 0.01, -0.01, 0.02]
    right_returns = [0.02, -0.01, 0.01, 0.0]
    daily = _calendarized_pair(left_returns, right_returns)

    board = pnl_overlap(daily)

    expected = float(pd.Series(left_returns).corr(pd.Series(right_returns)))
    assert _pair_value(board, "pnl_corr") == pytest.approx(expected)


def test_drawdown_correlation_is_rebuilt_on_common_active_days() -> None:
    left_returns = [0.01, 0.056, -0.005, -0.027, -0.028, 0.036, -0.05, -0.014]
    right_returns = [-0.011, -0.074, -0.014, 0.03, 0.007, -0.027, 0.021, 0.015]
    daily = _calendarized_pair(left_returns, right_returns)

    board = drawdown_overlap(daily)
    left_drawdown = (1 + pd.Series(left_returns)).cumprod()
    left_drawdown = left_drawdown / left_drawdown.cummax() - 1
    right_drawdown = (1 + pd.Series(right_returns)).cumprod()
    right_drawdown = right_drawdown / right_drawdown.cummax() - 1
    expected = float(left_drawdown.corr(right_drawdown))

    assert _pair_value(board, "drawdown_corr") == pytest.approx(expected)
    assert expected < 0.0
