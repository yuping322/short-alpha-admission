from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest


OPS = Path(__file__).resolve().parents[1] / "ops"
if str(OPS) not in sys.path:
    sys.path.insert(0, str(OPS))

from regime_check import _cascade_research_snapshot, _coverage_health, _trailing_continuity_health

from short_alpha_admission.cascade_model import CascadeModelError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PLACEHOLDER_CASCADE_CONFIG = PROJECT_ROOT / "config" / "regime" / "cascade_lr_v1.json"


class _FakeBenchmarkProvider:
    def __init__(self, benchmark: pd.DataFrame):
        self._benchmark = benchmark

    def read(self, dataset_id, request):
        if dataset_id == "benchmark_csi1000":
            return self._benchmark.copy()
        return pd.DataFrame()


def _synthetic_benchmark(periods: int = 200) -> pd.DataFrame:
    np.random.seed(2)
    dates = pd.bdate_range("2024-01-01", periods=periods)
    ret = np.random.randn(periods) * 0.01
    close = 5000.0 * np.cumprod(1 + ret)
    return pd.DataFrame({"trade_date": dates, "close": close, "daily_return": ret})


class TestCascadeResearchSnapshot:
    def test_placeholder_artifact_is_rejected(self):
        """The shipped cascade_lr_v1.json is a placeholder -- the OBSERVE_ONLY
        research channel must refuse it, not silently emit a fake signal."""
        provider = _FakeBenchmarkProvider(_synthetic_benchmark())
        trade_date = _synthetic_benchmark().iloc[-1]["trade_date"].strftime("%Y-%m-%d")
        with pytest.raises(CascadeModelError, match="not FROZEN"):
            _cascade_research_snapshot(provider, trade_date, PLACEHOLDER_CASCADE_CONFIG)

    def test_frozen_artifact_produces_observe_only_snapshot(self, tmp_path):
        import hashlib
        import json
        from short_alpha_admission.cascade_features import FEATURE_COLUMNS

        feature_order = list(FEATURE_COLUMNS)
        targets = {
            "TD": {"intercept": 0.0, "coef": [0.01] * len(feature_order)},
            "TU": {"intercept": 0.0, "coef": [-0.01] * len(feature_order)},
        }
        block = {"feature_order": feature_order, "targets": targets}
        payload = json.dumps(block, sort_keys=True, separators=(",", ":")).encode()
        artifact = {
            "schema_version": "cascade_lr_artifact/1.0",
            "status": "FROZEN",
            "feature_order": feature_order,
            "targets": targets,
            "coef_block_sha256": hashlib.sha256(payload).hexdigest(),
            "source_commit": "test-fixture",
            "training_window": ["2024-01-01", "2024-06-01"],
        }
        config_path = tmp_path / "cascade_test.json"
        config_path.write_text(json.dumps(artifact), encoding="utf-8")

        benchmark = _synthetic_benchmark()
        provider = _FakeBenchmarkProvider(benchmark)
        trade_date = benchmark.iloc[-1]["trade_date"].strftime("%Y-%m-%d")
        snapshot = _cascade_research_snapshot(provider, trade_date, config_path)

        assert snapshot["application_mode"] == "OBSERVE_ONLY"
        assert snapshot["model_status"] == "FROZEN"
        assert 0.0 <= snapshot["p_td"] <= 1.0
        assert 0.0 <= snapshot["p_tu"] <= 1.0
        assert "regime_status" not in snapshot
        assert "live_activation_allowed" not in snapshot


def test_coverage_health_passes_complete_inputs():
    status, coverage = _coverage_health(1000, 1000, 1000)
    assert status == "PASS"
    assert coverage["stock_daily_coverage"] == 1.0
    assert coverage["stk_limit_coverage"] == 1.0


def test_coverage_health_warns_on_thin_limit_snapshot():
    status, coverage = _coverage_health(1000, 980, 700)
    assert status == "WARN"
    assert coverage["stock_daily_coverage"] == 0.98
    assert coverage["stk_limit_coverage"] == 0.7


def test_coverage_health_blocks_on_thin_price_snapshot():
    status, coverage = _coverage_health(1000, 799, 1000)
    assert status == "BLOCK"
    assert coverage["stock_daily_coverage"] == 0.799


class _ContinuityProvider:
    def __init__(self, dates):
        self.dates = pd.to_datetime(dates)

    def read(self, dataset_id, request):
        assert dataset_id == "trade_calendar"
        return pd.DataFrame({"trade_date": self.dates, "is_open": 1})


def test_trailing_continuity_blocks_a_missing_exchange_session():
    dates = pd.date_range("2026-07-01", periods=21, freq="B")
    provider = _ContinuityProvider(dates)
    prices = pd.DataFrame({"trade_date": dates.delete(8)})

    status, detail = _trailing_continuity_health(provider, prices, "2026-07-29")

    assert status == "BLOCK"
    assert detail["missing_trade_dates"] == ["2026-07-13"]
