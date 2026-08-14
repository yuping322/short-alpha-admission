"""Tests for the large-cap vs. small-cap style rotation regime signal (style_rotation_features.py)."""

from __future__ import annotations

import pandas as pd
import pytest

from short_alpha_admission_extensions.research.style_rotation_features import (
    FEATURE_COLUMNS,
    BIG_SMALL_RATIO_THRESHOLD,
    compute_style_rotation_signal,
)

N_DAYS = 25
RET_HORIZON = 20
# 10 distinctly-mcap-ranked stocks: ranks 1-2 are the bottom quintile
# ("small" basket, rank_pct <= 0.2), ranks 8-10 are the top quintile
# ("big" basket, rank_pct >= 0.8 -- note this is INCLUSIVE, so rank 8 at
# exactly 0.8 is part of the big basket too, verified by direct
# simulation). Ranks 3-7 are filler, excluded from both baskets.
SMALL_RANKS = [1, 2]
BIG_RANKS = [8, 9, 10]


def _make_panel(small_return: float, big_return: float) -> pd.DataFrame:
    dates = pd.bdate_range("2023-01-02", periods=N_DAYS)
    returns = {r: 0.0 for r in range(1, 11)}
    for r in SMALL_RANKS:
        returns[r] = small_return
    for r in BIG_RANKS:
        returns[r] = big_return
    rows = []
    for rank_i in range(1, 11):
        code = f"stock_{rank_i}"
        target = returns[rank_i]
        for di, d in enumerate(dates):
            price = 10.0 * (1 + target * di / RET_HORIZON)
            rows.append({"stock_code": code, "trade_date": d, "close": price, "circ_mv_cny": rank_i * 1e8})
    return pd.DataFrame(rows)


class TestComputeStyleRotationSignal:
    def test_big_dominant_regime(self):
        panel = _make_panel(small_return=0.30, big_return=0.50)
        out = compute_style_rotation_signal(panel)
        assert not out.empty
        assert list(out.columns) == ["trade_date"] + FEATURE_COLUMNS
        first = out.iloc[0]
        assert first["mean_small_ret20"] == pytest.approx(0.30, rel=1e-6)
        assert first["mean_big_ret20"] == pytest.approx(0.50, rel=1e-6)
        assert first["big_small_ratio"] == pytest.approx(0.50 / 0.30, rel=1e-6)
        assert first["regime"] == "BIG"

    def test_small_dominant_regime(self):
        panel = _make_panel(small_return=0.50, big_return=0.30)
        out = compute_style_rotation_signal(panel)
        first = out.iloc[0]
        assert first["regime"] == "SMALL"
        assert first["big_small_ratio"] < BIG_SMALL_RATIO_THRESHOLD

    def test_indeterminate_when_small_return_non_positive(self):
        panel = _make_panel(small_return=0.0, big_return=0.30)
        out = compute_style_rotation_signal(panel)
        first = out.iloc[0]
        assert first["regime"] == "INDETERMINATE"

    def test_ratio_exactly_at_threshold_is_small_not_big(self):
        """The source's rule is a strict `> 1.2` for BIG; exactly 1.2 must
        fall to SMALL, not BIG."""
        # big/small = 1.2 exactly: small=0.30 * 1.2 = 0.36
        panel = _make_panel(small_return=0.30, big_return=0.36)
        out = compute_style_rotation_signal(panel)
        first = out.iloc[0]
        assert first["big_small_ratio"] == pytest.approx(1.2, rel=1e-6)
        assert first["regime"] == "SMALL"

    def test_dates_without_enough_history_are_dropped_not_nan_filled(self):
        panel = _make_panel(small_return=0.30, big_return=0.50)
        out = compute_style_rotation_signal(panel)
        # Only trade dates with di >= RET_HORIZON can have a ret20 value;
        # there are N_DAYS - RET_HORIZON such dates.
        assert len(out) == N_DAYS - RET_HORIZON

    def test_empty_panel_returns_empty_with_correct_columns(self):
        out = compute_style_rotation_signal(pd.DataFrame())
        assert out.empty
        assert list(out.columns) == ["trade_date"] + FEATURE_COLUMNS
