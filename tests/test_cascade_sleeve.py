"""Tests for the Cascade sleeve strategy (cascade_sleeve.py).

The central property under test: this strategy MUST fail closed against
the shipped placeholder coefficient artifact. A production-looking
build_cascade_sleeve() call with the default config must raise, not
silently produce a "base only, never overridden" signal.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission_extensions.research.cascade_features import FEATURE_COLUMNS
from short_alpha_admission_extensions.research.cascade_model import CascadeModelError
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission_extensions.strategies.cascade_sleeve import (
    STRATEGY_VERSION,
    DEFAULT_CASCADE_CONFIG,
    build_cascade_sleeve,
    _compute_base_score,
)

N_STOCKS = 50
N_DAYS = 260


@pytest.fixture
def synthetic_panel() -> pd.DataFrame:
    np.random.seed(41)
    stocks = [f"stock_{i:04d}" for i in range(N_STOCKS)]
    base_prices = np.cumprod(1 + np.random.randn(N_DAYS, N_STOCKS) * 0.015, axis=0) * 10.0
    base_prices[base_prices < 1.0] = 1.0
    dates = pd.bdate_range("2024-01-01", periods=N_DAYS)
    rows = []
    for si, s in enumerate(stocks):
        for di, d in enumerate(dates):
            p = base_prices[di, si]
            rows.append({
                "stock_code": s, "trade_date": d,
                "open": p * 0.999, "high": p * 1.02, "low": p * 0.98, "close": p,
                "volume_shares": 1_000_000.0, "amount_cny": p * 1_000_000.0, "vwap": p * 0.998,
            })
    return pd.DataFrame(rows).sort_values(["stock_code", "trade_date"]).reset_index(drop=True)


@pytest.fixture
def synthetic_benchmark() -> pd.DataFrame:
    np.random.seed(43)
    n = 300
    dates = pd.bdate_range("2024-01-01", periods=n)
    ret = np.random.randn(n) * 0.01
    close = 5000.0 * np.cumprod(1 + ret)
    return pd.DataFrame({"trade_date": dates, "close": close, "daily_return": ret})


@pytest.fixture
def mock_provider(synthetic_panel: pd.DataFrame, synthetic_benchmark: pd.DataFrame) -> MarketDataProvider:
    class MockProvider(MarketDataProvider):
        def __init__(self, panel, benchmark):
            self._panel = panel
            self._benchmark = benchmark

        def universe(self, pool: str, as_of: str | None = None) -> list[str]:
            return list(self._panel["stock_code"].unique())

        def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
            if dataset_id == "stock_daily":
                cols = ["stock_code", "trade_date", "open", "high", "low", "close",
                        "volume_shares", "amount_cny", "vwap"]
                return self._panel[cols].copy()
            if dataset_id == "benchmark_csi1000":
                return self._benchmark.copy()
            return pd.DataFrame()

        def known_at(self, dataset_ids, dates):
            return pd.Series(dtype=str) if dates.empty else pd.Series(
                pd.to_datetime(dates).map(lambda d: f"{d.date()}T18:00:00+08:00"),
                index=dates.index,
            )

    return MockProvider(synthetic_panel, synthetic_benchmark)


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    return tmp_path


def _write_frozen_artifact(tmp_path: Path, td_coef_scale: float = 0.0) -> Path:
    feature_order = list(FEATURE_COLUMNS)
    targets = {
        "TD": {"intercept": 0.0, "coef": [td_coef_scale] * len(feature_order)},
        "TU": {"intercept": 0.0, "coef": [0.0] * len(feature_order)},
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
    path = tmp_path / "cascade_frozen_test.json"
    path.write_text(json.dumps(artifact), encoding="utf-8")
    return path


class TestFailClosedByDefault:
    def test_default_config_raises_against_shipped_placeholder(self, mock_provider, project_root):
        with pytest.raises(CascadeModelError, match="not FROZEN"):
            build_cascade_sleeve(
                project_root, "2024-06-01", "2024-10-01", data_provider=mock_provider,
            )

    def test_default_cascade_config_path_points_at_shipped_placeholder(self):
        assert DEFAULT_CASCADE_CONFIG.exists()
        artifact = json.loads(DEFAULT_CASCADE_CONFIG.read_text(encoding="utf-8"))
        assert artifact["status"] == "PLACEHOLDER_NOT_FOR_ADMISSION_USE"


class TestComputeBaseScore:
    def test_shape(self, synthetic_panel):
        result = _compute_base_score(synthetic_panel)
        assert len(result) == len(synthetic_panel)


class TestBuildWithFrozenTestArtifact:
    """These use a locally-constructed FROZEN artifact (not the shipped
    placeholder) purely to prove the compute path itself is correct --
    they are not a claim that any real Cascade weights exist."""

    def test_all_zero_coefficients_never_override(self, mock_provider, project_root):
        config = _write_frozen_artifact(project_root, td_coef_scale=0.0)
        signals, daily = build_cascade_sleeve(
            project_root, "2024-06-01", "2024-10-01",
            data_provider=mock_provider, cascade_config=config,
        )
        # p_td is a constant sigmoid(0)=0.5 for every date with all-zero
        # coefficients, which never exceeds CASCADE_OVERRIDE_THRESHOLD
        # (0.75) -- so the base selection should run on every date.
        assert not signals.empty
        assert daily["strategy_id"].iloc[0] == "cascade_regime_v1"
        assert daily["strategy_version"].iloc[0] == STRATEGY_VERSION

    def test_extreme_positive_coefficients_override_every_date(self, mock_provider, project_root):
        config = _write_frozen_artifact(project_root, td_coef_scale=50.0)
        signals, daily = build_cascade_sleeve(
            project_root, "2024-06-01", "2024-10-01",
            data_provider=mock_provider, cascade_config=config,
        )
        # Extremely large positive coefficients push sigmoid(z) -> 1.0 for
        # any nonzero feature vector, which should push p_td above the
        # override threshold on effectively every date, producing an
        # empty (all-cash) board.
        assert signals.empty
        assert daily.empty

    def test_weights_sum_to_one(self, mock_provider, project_root):
        config = _write_frozen_artifact(project_root, td_coef_scale=0.0)
        signals, daily = build_cascade_sleeve(
            project_root, "2024-06-01", "2024-10-01",
            data_provider=mock_provider, cascade_config=config,
        )
        if not signals.empty:
            sums = signals.groupby("signal_date")["target_weight"].sum()
            assert sums.between(0.99, 1.01).all()

    def test_empty_benchmark_returns_empty(self, synthetic_panel, project_root):
        class NoBenchmarkProvider(MarketDataProvider):
            def __init__(self, panel):
                self._panel = panel
            def universe(self, pool, as_of=None):
                return list(self._panel["stock_code"].unique())
            def read(self, dataset_id, request):
                if dataset_id == "stock_daily":
                    cols = ["stock_code", "trade_date", "open", "high", "low", "close",
                            "volume_shares", "amount_cny", "vwap"]
                    return self._panel[cols].copy()
                return pd.DataFrame()
            def known_at(self, dataset_ids, dates):
                return pd.Series(dtype=str)

        config = _write_frozen_artifact(project_root, td_coef_scale=0.0)
        signals, daily = build_cascade_sleeve(
            project_root, "2024-06-01", "2024-10-01",
            data_provider=NoBenchmarkProvider(synthetic_panel), cascade_config=config,
        )
        assert signals.empty
        assert daily.empty

    def test_empty_panel(self, project_root):
        class EmptyProvider(MarketDataProvider):
            def universe(self, pool, as_of=None):
                return []
            def read(self, dataset_id, request):
                return pd.DataFrame()
            def known_at(self, dataset_ids, dates):
                return pd.Series(dtype=str)

        config = _write_frozen_artifact(project_root, td_coef_scale=0.0)
        signals, daily = build_cascade_sleeve(
            project_root, "2024-06-01", "2024-10-01",
            data_provider=EmptyProvider(), cascade_config=config,
        )
        assert signals.empty
        assert daily.empty


class TestPITCompliance:
    def test_known_at_not_in_future(self, mock_provider, project_root):
        from short_alpha_admission.data.pit import validate_known_at

        config = _write_frozen_artifact(project_root, td_coef_scale=0.0)
        signals, _ = build_cascade_sleeve(
            project_root, "2024-06-01", "2024-10-01",
            data_provider=mock_provider, cascade_config=config,
        )
        if not signals.empty:
            violations = validate_known_at(signals)
            assert violations.empty


class TestRegistryIntegration:
    def test_registry_entry_resolves(self):
        from short_alpha_admission.plugins.registry import resolve_registry

        project_root = Path(__file__).resolve().parent.parent
        specs = resolve_registry(project_root, strategy_ids=["cascade_regime_v1"])
        assert len(specs) == 1
        assert specs[0].hold_days == 10
        assert specs[0].card_path.exists()

    def test_registry_builder_fails_closed_with_default_registry_wiring(self):
        """The registry-wired builder (no explicit cascade_config override)
        must exercise the same fail-closed path a real admission attempt
        would hit."""
        from short_alpha_admission.plugins.registry import resolve_registry

        project_root = Path(__file__).resolve().parent.parent
        specs = resolve_registry(project_root, strategy_ids=["cascade_regime_v1"])
        spec = specs[0]

        class DummyProvider(MarketDataProvider):
            def universe(self, pool, as_of=None):
                return []
            def read(self, dataset_id, request):
                return pd.DataFrame()
            def known_at(self, dataset_ids, dates):
                return pd.Series(dtype=str)

        with pytest.raises(CascadeModelError):
            spec.builder(project_root, "2024-06-01", "2024-10-01", data_provider=DummyProvider())
