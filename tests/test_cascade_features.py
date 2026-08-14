"""Tests for the Cascade regime-transition feature pipeline (cascade_features.py)."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission_extensions.research.cascade_features import (
    FEATURE_COLUMNS,
    PRICE_POSITION_WINDOW,
    compute_cascade_features,
)


@pytest.fixture
def synthetic_benchmark() -> pd.DataFrame:
    np.random.seed(5)
    n = 200
    dates = pd.bdate_range("2024-01-01", periods=n)
    ret = np.random.randn(n) * 0.01
    close = 5000.0 * np.cumprod(1 + ret)
    return pd.DataFrame({"trade_date": dates, "close": close, "daily_return": ret})


class TestComputeCascadeFeatures:
    def test_columns_present(self, synthetic_benchmark):
        out = compute_cascade_features(synthetic_benchmark)
        assert list(out.columns) == ["trade_date"] + FEATURE_COLUMNS

    def test_empty_input(self):
        out = compute_cascade_features(pd.DataFrame(columns=["trade_date", "close", "daily_return"]))
        assert out.empty
        assert list(out.columns) == ["trade_date"] + FEATURE_COLUMNS

    def test_ret_5d_hand_computed(self):
        panel = pd.DataFrame({
            "trade_date": pd.bdate_range("2024-01-01", periods=7),
            "close": [100.0, 101.0, 102.0, 103.0, 104.0, 105.0, 110.0],
            "daily_return": [0.0, 0.01, 0.0099, 0.0098, 0.0097, 0.0096, 0.0476],
        })
        out = compute_cascade_features(panel)
        # ret_5d at the last row (index 6) compares close[6] to close[6-5]=close[1]=101.0.
        expected = 110.0 / 101.0 - 1.0
        assert out["ret_5d"].iloc[-1] == pytest.approx(expected, rel=1e-9)

    def test_vol_5d_hand_computed(self):
        rets = [0.01, -0.01, 0.02, -0.02, 0.01, 0.0]
        panel = pd.DataFrame({
            "trade_date": pd.bdate_range("2024-01-01", periods=len(rets)),
            "close": 100.0 * np.cumprod(1 + np.array(rets)),
            "daily_return": rets,
        })
        out = compute_cascade_features(panel)
        expected = pd.Series(rets[-5:]).std()
        assert out["vol_5d"].iloc[-1] == pytest.approx(expected, rel=1e-9)

    def test_price_position_bounds(self, synthetic_benchmark):
        out = compute_cascade_features(synthetic_benchmark)
        valid = out["price_position"].dropna()
        assert (valid >= -1e-9).all()
        assert (valid <= 1 + 1e-9).all()

    def test_price_position_hand_computed_at_min_and_max(self):
        # 60 days flat at 100, then one day at 50 (new min) then one at 150 (new max)
        closes = [100.0] * PRICE_POSITION_WINDOW + [50.0, 150.0]
        rets = [0.0] * len(closes)
        panel = pd.DataFrame({
            "trade_date": pd.bdate_range("2024-01-01", periods=len(closes)),
            "close": closes,
            "daily_return": rets,
        })
        out = compute_cascade_features(panel)
        assert out["price_position"].iloc[-2] == pytest.approx(0.0, abs=1e-9)  # at new min
        assert out["price_position"].iloc[-1] == pytest.approx(1.0, abs=1e-9)  # at new max

    def test_atr_ratio_is_vol_ratio_proxy(self, synthetic_benchmark):
        out = compute_cascade_features(synthetic_benchmark)
        row = out.dropna(subset=["vol_5d", "vol_20d", "atr_ratio"]).iloc[-1]
        assert row["atr_ratio"] == pytest.approx(row["vol_5d"] / row["vol_20d"], rel=1e-9)

    def test_early_rows_are_nan_not_dropped(self, synthetic_benchmark):
        out = compute_cascade_features(synthetic_benchmark)
        assert len(out) == len(synthetic_benchmark)
        assert out["ret_60d"].iloc[0:60].isna().all()
