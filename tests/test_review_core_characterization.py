"""Characterization tests for short_alpha_admission.review.core.

Pins the CURRENT observable behavior of every function in this module
before any refactor -- including quirks that look like bugs -- so a
future change (e.g. delegating ``max_drawdown``/``metrics`` to
quant_core.evaluation.performance, the way overlap.py's ``_drawdown``
already delegates to ``drawdown_series``) can be verified against this
file rather than against intuition.

This file intentionally does NOT change any production code. It exists
because review/core.py had zero prior test coverage of its own for most
of these functions (test_review_schema.py::TestFunctionLevelMetrics
covers two thin cases of ``metrics``/``max_drawdown``); everything below
is new.

Known quant_core.evaluation.performance divergences (confirmed by
running both sides side by side, not assumed):

1. Zero-variance sentinel. ``metrics()``'s sharpe is NaN when
   ``values.std(ddof=0)`` is falsy -- but that only actually happens for
   an EXACTLY-zero std (e.g. a single observation, or all-zero returns).
   A "constant" series of a repeated non-zero float (e.g. ``[0.01] * 100``)
   does NOT hit this path: pandas' ``.mean()``/``.std()`` accumulate enough
   floating-point rounding noise that std comes back as a tiny nonzero
   value (~1e-18 in the case tested below), so sharpe is a huge finite
   number instead of NaN. quant_core.evaluation.performance.sharpe_ratio
   uses an explicit tolerance (``std_r < 1e-15`` -> return 0.0) precisely
   to avoid this trap; this module has no such tolerance, so its
   "zero-variance -> NaN" contract is unreliable exactly when it matters
   most (near-constant real data).

2. Single-observation guard. quant_core's ``annualized_return``/
   ``sharpe_ratio`` special-case ``len(valid) < 2`` and return ``0.0``.
   This module's ``metrics()`` has no such guard: with exactly one
   observation it still computes a real (non-zero) ``ann_return`` from
   that single point (see ``test_metrics_single_observation_has_no_guard``
   below) -- only ``sharpe`` incidentally comes out NaN, and only because
   a single point has an exactly-zero std (divergence 1 does not save it
   here, since a true single-point std is exactly 0.0, not noisy).

Investigated and found NOT to be a real divergence, despite differing
NaN-handling code (documented so nobody re-investigates this): this
module's standalone ``max_drawdown(values)`` does
``(1 + values.fillna(0)).cumprod()`` where quant_core's would ``dropna()``
first. For the *drawdown value* (not the index alignment) these are
numerically identical: a filled-in ``0`` return is a ``1.0`` multiplier in
the cumprod, which is a no-op -- exactly what dropping the row does to
the running product. ``test_max_drawdown_nan_fill_equals_dropna`` pins
this equivalence directly.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.review.core import (
    _best_year_contribution,
    _default_evidence_status,
    _top_n_day_contribution,
    _top_n_name_contribution,
    _weak_period_regime_tags,
    add_evidence_status,
    max_drawdown,
    metrics,
    strategy_board,
    strategy_board_extended,
)


# --------------------------------------------------------------------------
# max_drawdown
# --------------------------------------------------------------------------


def test_max_drawdown_empty_series_is_nan():
    assert np.isnan(max_drawdown(pd.Series([], dtype=float)))


def test_max_drawdown_single_value_is_zero():
    # A single observation has no prior peak to fall from.
    assert max_drawdown(pd.Series([0.05])) == 0.0


def test_max_drawdown_hand_computed():
    # nav: 1.0 -> 1.10 -> 0.99 -> 1.089; peak 1.10; trough 0.99 -> dd = -0.1
    returns = pd.Series([0.10, -0.10, 0.10])
    assert max_drawdown(returns) == pytest.approx(-0.1)


def test_max_drawdown_all_gains_is_zero():
    assert max_drawdown(pd.Series([0.01, 0.02, 0.03])) == pytest.approx(0.0)


def test_max_drawdown_nan_fill_equals_dropna():
    # See module docstring point "Investigated and found NOT to be a real
    # divergence": fillna(0) and dropna produce the same drawdown value.
    with_nan = pd.Series([0.05, np.nan, -0.20, 0.10, np.nan, 0.03])
    dropped = with_nan.dropna()
    assert max_drawdown(with_nan) == pytest.approx(max_drawdown(dropped))


def test_max_drawdown_all_nan_is_zero():
    # fillna(0) on an all-NaN series gives an all-zero nav path.
    assert max_drawdown(pd.Series([np.nan, np.nan])) == 0.0


# --------------------------------------------------------------------------
# metrics
# --------------------------------------------------------------------------


def test_metrics_empty_series():
    m = metrics(pd.Series([], dtype=float))
    assert m["n_days"] == 0
    for key in ("mean", "ann_return", "sharpe", "max_drawdown", "win_rate", "total_return"):
        assert np.isnan(m[key])


def test_metrics_single_observation_has_no_guard():
    # Divergence 2: no len<2 guard, so ann_return is a real, non-zero
    # number extrapolated from a single day -- quant_core would return 0.0.
    m = metrics(pd.Series([0.05]))
    assert m["n_days"] == 1
    assert m["ann_return"] == pytest.approx(0.05 * 252)
    assert np.isnan(m["sharpe"])  # single point -> exactly-zero std
    assert m["max_drawdown"] == 0.0
    assert m["win_rate"] == 1.0
    assert m["total_return"] == pytest.approx(0.05)


def test_metrics_all_zero_returns_gives_nan_sharpe():
    # A genuinely exact (not just floating-point-near) zero std.
    m = metrics(pd.Series([0.0] * 10))
    assert m["n_days"] == 10
    assert np.isnan(m["sharpe"])


def test_metrics_repeated_nonzero_value_does_not_reliably_hit_nan_sentinel():
    # Divergence 1: a "constant" series of a repeated non-zero float does
    # NOT produce an exactly-zero std due to floating-point accumulation
    # noise in .mean()/.std(), so sharpe comes out as a huge finite number
    # rather than the NaN the zero-variance branch is meant to signal.
    const = pd.Series([0.01] * 100)
    std = const.std(ddof=0)
    assert std != 0.0  # the noise this divergence depends on
    m = metrics(const)
    assert math.isfinite(m["sharpe"])
    assert m["sharpe"] > 1e6


def test_metrics_hand_computed_normal_series():
    values = pd.Series([0.01, -0.02, 0.03, 0.0, 0.015])
    m = metrics(values)
    assert m["n_days"] == 5
    assert m["mean"] == pytest.approx(values.mean())
    assert m["ann_return"] == pytest.approx(values.mean() * 252)
    std = values.std(ddof=0)
    assert m["sharpe"] == pytest.approx(values.mean() / std * math.sqrt(252))
    assert m["win_rate"] == pytest.approx(3 / 5)
    assert m["total_return"] == pytest.approx((1 + values).prod() - 1)


def test_metrics_coerces_non_numeric_and_drops_nan():
    values = pd.Series(["0.01", "bad", None, "0.02"])
    m = metrics(values)
    assert m["n_days"] == 2
    assert m["mean"] == pytest.approx(0.015)


# --------------------------------------------------------------------------
# _best_year_contribution
# --------------------------------------------------------------------------


def test_best_year_contribution_empty():
    result = _best_year_contribution(pd.Series([], dtype=float))
    assert result["best_year"] is None
    assert np.isnan(result["best_year_contribution"])
    assert np.isnan(result["ex_best_year_return"])
    assert np.isnan(result["ex_best_year_sharpe"])


def test_best_year_contribution_hand_computed():
    idx = pd.date_range("2022-01-01", periods=6, freq="YS")
    returns = pd.Series([0.1, -0.05, 0.2, 0.0, 0.15, -0.02], index=idx)
    result = _best_year_contribution(returns)
    assert result["best_year"] == 2024  # index 2 -> third year -> 0.2 * 252
    assert result["best_year_contribution"] == pytest.approx(0.2 * 252)
    ex_best = returns[returns.index.year != 2024]
    assert result["ex_best_year_return"] == pytest.approx(ex_best.mean() * 252)
    expected_sharpe = ex_best.mean() / ex_best.std() * math.sqrt(252)
    assert result["ex_best_year_sharpe"] == pytest.approx(expected_sharpe)


def test_best_year_contribution_single_year_gives_nan_ex_best():
    idx = pd.date_range("2024-01-01", periods=3, freq="D")
    returns = pd.Series([0.01, 0.02, -0.01], index=idx)
    result = _best_year_contribution(returns)
    assert result["best_year"] == 2024
    assert np.isnan(result["ex_best_year_return"])
    assert np.isnan(result["ex_best_year_sharpe"])


# --------------------------------------------------------------------------
# _top_n_day_contribution
# --------------------------------------------------------------------------


def test_top_n_day_contribution_empty():
    assert np.isnan(_top_n_day_contribution(pd.Series([], dtype=float)))


def test_top_n_day_contribution_zero_total_return_is_nan():
    # Exact cancellation: (1+1.0)*(1-0.5) - 1 == 0.0 -> guarded, not 0/0.
    returns = pd.Series([1.0, -0.5])
    assert np.isnan(_top_n_day_contribution(returns))


def test_top_n_day_contribution_hand_computed():
    returns = pd.Series([0.05, -0.02, 0.10, 0.03, -0.01])
    total = float((1 + returns).prod() - 1)
    top2 = returns.nlargest(2)
    expected = float((1 + top2).prod() - 1) / abs(total)
    assert _top_n_day_contribution(returns, n=2) == pytest.approx(expected)


# --------------------------------------------------------------------------
# _top_n_name_contribution
# --------------------------------------------------------------------------


def test_top_n_name_contribution_empty_inputs():
    empty = pd.DataFrame()
    returns = pd.Series([0.01])
    assert np.isnan(_top_n_name_contribution(empty, returns))
    assert np.isnan(_top_n_name_contribution(pd.DataFrame({"a": [1]}), pd.Series([], dtype=float)))


def test_top_n_name_contribution_missing_required_columns_is_nan():
    holdings = pd.DataFrame({"not_stock_code": ["a"], "not_net_contribution": [1.0]})
    assert np.isnan(_top_n_name_contribution(holdings, pd.Series([0.01])))


def test_top_n_name_contribution_hand_computed():
    holdings = pd.DataFrame(
        {"stock_code": ["a", "b", "a", "c"], "net_contribution": [1.0, -2.0, 0.5, 3.0]}
    )
    returns = pd.Series([0.05, -0.02, 0.1, 0.03, -0.01])
    # by_name abs sums: a=1.5, b=2.0, c=3.0; total=6.5; top2 (c=3.0,b=2.0)=5.0
    result = _top_n_name_contribution(holdings, returns, n=2)
    assert result == pytest.approx(5.0 / 6.5)


# --------------------------------------------------------------------------
# _weak_period_regime_tags
# --------------------------------------------------------------------------


def test_weak_period_regime_tags_empty_returns_or_no_snapshot():
    assert _weak_period_regime_tags(pd.Series([], dtype=float)) == ""
    idx = pd.date_range("2024-01-01", periods=5, freq="D")
    returns = pd.Series([0.01, -0.02, 0.03, -0.01, 0.0], index=idx)
    assert _weak_period_regime_tags(returns, None) == ""
    assert _weak_period_regime_tags(returns, pd.DataFrame()) == ""


def test_weak_period_regime_tags_hand_computed():
    # returns.index must be named "trade_date" -- real callers get this for
    # free from strategy_board_extended's group.set_index("trade_date").
    idx = pd.date_range("2024-01-01", periods=5, freq="D", name="trade_date")
    returns = pd.Series([0.01, -0.05, 0.03, -0.02, 0.0], index=idx)
    regime = pd.DataFrame({"trade_date": idx, "status": ["bull", "bear", "bull", "bear", "bull"]})
    tags = _weak_period_regime_tags(returns, regime)
    # worst 20% quantile threshold picks the single worst day (-0.05, bear).
    assert tags == "bear"


# --------------------------------------------------------------------------
# strategy_board / strategy_board_extended / evidence_status
# --------------------------------------------------------------------------


def _daily_frame():
    idx = list(pd.date_range("2024-01-01", periods=4, freq="D")) * 2
    return pd.DataFrame(
        {
            "strategy_id": ["s1"] * 4 + ["s2"] * 4,
            "strategy_version": ["v1"] * 4 + ["v1"] * 4,
            "trade_date": idx,
            "net_return": [0.01, -0.02, 0.03, 0.0, 0.02, 0.01, -0.01, 0.0],
            "active_positions": [5, 5, 4, 4, 3, 3, 3, 3],
            "capital_usage": [0.5, 0.5, 0.4, 0.4, 0.3, 0.3, 0.3, 0.3],
        }
    )


def test_strategy_board_groups_by_strategy_and_version():
    board = strategy_board(_daily_frame())
    assert set(board["strategy_id"]) == {"s1", "s2"}
    assert list(board.columns[:2]) == ["strategy_id", "strategy_version"]
    s1_row = board[board["strategy_id"] == "s1"].iloc[0]
    assert s1_row["n_days"] == 4
    assert s1_row["avg_active_positions"] == pytest.approx(4.5)
    assert s1_row["avg_capital_usage"] == pytest.approx(0.45)


def test_strategy_board_extended_adds_evidence_status_by_default():
    board = strategy_board_extended(_daily_frame())
    assert "evidence_status" in board.columns
    assert "top_5_day_contribution" in board.columns
    assert "top_10_name_contribution" in board.columns
    assert board["top_10_name_contribution"].isna().all()  # no holdings passed


def test_default_evidence_status_insufficient_sample_when_zero_days():
    board = pd.DataFrame([{"n_days": 0, "sharpe": np.nan, "ann_return": np.nan}])
    assert _default_evidence_status(board) == ["insufficient_sample"]


def test_default_evidence_status_ok_when_metrics_present():
    board = pd.DataFrame([{"n_days": 10, "sharpe": 1.2, "ann_return": 0.1}])
    assert _default_evidence_status(board) == ["ok"]


def test_add_evidence_status_empty_board_passthrough():
    empty = pd.DataFrame()
    result = add_evidence_status(empty)
    assert result.empty


def test_add_evidence_status_admission_decision_blocked():
    board = pd.DataFrame([{"admission_decision": "DataBlocked", "n_days": 5}])
    result = add_evidence_status(board)
    assert result["evidence_status"].tolist() == ["blocked"]


def test_add_evidence_status_zero_days_is_insufficient_sample():
    board = pd.DataFrame([{"n_days": 0}])
    result = add_evidence_status(board)
    assert result["evidence_status"].tolist() == ["insufficient_sample"]
