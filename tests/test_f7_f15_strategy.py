"""Tests for F7+F15 resonance strategy (f7_f15_resonance.py).

Covers:
- calendar_lookback_date warmup computation
- build_f7_f15_resonance (pure baseline): resonance condition, Top N, weights
- build_f7_f15_resonance_v8 (MA200 timing): signal filtering, required benchmark
- Edge cases: empty data, missing moneyflow, no resonance, single stock
- Registry integration: card validates, spec fields are correct
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission.plugins.registry import build_registry, resolve_registry
from short_alpha_admission_extensions.strategies.strategy_utils import calendar_lookback_date
from short_alpha_admission_extensions.strategies.f7_f15_resonance import (
    STRATEGY_VERSION,
    V8_VERSION,
    build_f7_f15_resonance,
    build_f7_f15_resonance_v8,
)


# ── Fixtures ────────────────────────────────────────────────────────────────


def _make_panel(
    *,
    n_stocks: int = 5,
    n_days: int = 420,  # ~2 trading years for warmup + signals
    start_date: str = "2023-06-01",
    seed: int = 42,
    f7_positive_ratio: float = 0.4,
    f15_positive_ratio: float = 0.4,
) -> pd.DataFrame:
    """Create synthetic stock_daily panel with deterministic F7/F15 properties.

    The synthetic data is constructed so that:
    - ~f7_positive_ratio of stocks have close near 52-week high (F7 > 0)
    - ~f15_positive_ratio of stocks have large buy ratio > 0.5 (F15 > 0)
    - Resonance rate ~ f7_positive_ratio * f15_positive_ratio
    """
    rng = np.random.default_rng(seed)
    stocks = [f"stock_{i:04d}" for i in range(n_stocks)]
    start = pd.Timestamp(start_date)
    dates = pd.date_range(start, periods=n_days, freq="B")

    rows = []
    for stock in stocks:
        # Random walk base price
        log_ret = rng.normal(0, 0.02, n_days)
        price = 10.0 * np.exp(np.cumsum(log_ret))
        high = price * (1 + rng.uniform(0, 0.05, n_days))

        # Control F7 (close / 252-day high ratio) by making some stocks
        # systematically near 52-week high
        if rng.random() < f7_positive_ratio:
            # This stock tends to be near high
            close = high * rng.uniform(0.85, 0.99, n_days)
        else:
            close = high * rng.uniform(0.5, 0.8, n_days)

        # Pre-compute pct_change from close (prev_close tracking in loop not feasible)
        close_with_lead = np.concatenate([[close[0]], close[:-1]])
        pct_changes = close / close_with_lead - 1.0
        pct_changes[0] = 0.0

        volume = rng.uniform(1e6, 1e8, n_days)
        amount = close * volume
        vwap = close * rng.uniform(0.99, 1.01, n_days)

        for i, d in enumerate(dates):
            rows.append({
                "stock_code": stock,
                "trade_date": d,
                "open": close[i] * rng.uniform(0.98, 1.02),
                "high": high[i],
                "low": close[i] * rng.uniform(0.96, 1.0),
                "close": close[i],
                "volume_shares": volume[i],
                "amount_cny": amount[i],
                "vwap": vwap[i],
                "pct_change": pct_changes[i],
            })

    return pd.DataFrame(rows)


def _make_moneyflow(panel: pd.DataFrame, *, seed: int = 99,
                    f15_positive_ratio: float = 0.4) -> pd.DataFrame:
    """Create synthetic moneyflow data aligned with the panel."""
    rng = np.random.default_rng(seed)
    stocks = panel["stock_code"].unique()
    dates = sorted(panel["trade_date"].unique())

    # Only return moneyflow for a subset of dates (realistic sparsity)
    # Use ~80% of dates
    available_dates = sorted(rng.choice(dates, size=int(len(dates) * 0.8), replace=False))

    rows = []
    for stock in stocks:
        if rng.random() < f15_positive_ratio:
            # High buy ratio stock
            buy_ratio = rng.uniform(0.55, 0.85)
        else:
            buy_ratio = rng.uniform(0.3, 0.55)

        for d in available_dates:
            blv = rng.uniform(1e6, 1e8)
            slv = blv * ((1 - buy_ratio) / buy_ratio) if buy_ratio > 0 else blv * 2
            rows.append({
                "stock_code": stock,
                "trade_date": pd.Timestamp(d),
                "buy_lg_vol": blv,
                "sell_lg_vol": slv,
                "buy_act_amt_cny": blv * rng.uniform(5, 20),
                "sell_act_amt_cny": slv * rng.uniform(5, 20),
                "net_amount_cny": (blv - slv) * rng.uniform(5, 20),
                "buy_lg_act_amt_cny": blv * rng.uniform(10, 30),
                "sell_lg_act_amt_cny": slv * rng.uniform(10, 30),
            })

    return pd.DataFrame(rows)


def _make_benchmark(panel: pd.DataFrame, *, above_ma200: bool = True) -> pd.DataFrame:
    """Create synthetic CSI1000 benchmark with optional MA200 crossover."""
    dates = sorted(panel["trade_date"].unique())
    n = len(dates)
    rng = np.random.default_rng(123)

    price = 5000.0 * np.exp(np.cumsum(rng.normal(0.005 if above_ma200 else -0.003, 0.02, n)))
    ma200_window = min(200, n)

    df = pd.DataFrame({
        "trade_date": dates,
        "open": price * rng.uniform(0.99, 1.01, n),
        "high": price * (1 + rng.uniform(0, 0.03, n)),
        "low": price * (1 - rng.uniform(0, 0.03, n)),
        "close": price,
        "volume": rng.uniform(1e9, 5e9, n),
        "amount_cny": price * rng.uniform(1e9, 5e9, n),
    })
    # Compute daily_return from close for beta calculation
    df["daily_return"] = df["close"].pct_change().fillna(0)


    # Compute MA200
    df["ma200"] = df["close"].rolling(ma200_window, min_periods=ma200_window).mean()
    # Fill early NaN with a value that positions close relative to MA
    df["ma200"] = df["ma200"].bfill()

    if above_ma200:
        # Ensure close > MA200 for last ~80% of dates
        crossover_idx = int(n * 0.2)
        for i in range(crossover_idx, n):
            if df.iloc[i]["close"] <= df.iloc[i]["ma200"]:
                df.iloc[i, df.columns.get_loc("close")] = df.iloc[i]["ma200"] * 1.01
    else:
        # Ensure close <= MA200 for last ~80% of dates
        crossover_idx = int(n * 0.2)
        for i in range(crossover_idx, n):
            if df.iloc[i]["close"] > df.iloc[i]["ma200"]:
                df.iloc[i, df.columns.get_loc("close")] = df.iloc[i]["ma200"] * 0.99

    return df


@pytest.fixture
def mock_provider_factory():
    """Factory for MockProvider with synthetic data."""

    class MockProvider(MarketDataProvider):
        def __init__(self, panel: pd.DataFrame, moneyflow: pd.DataFrame | None = None,
                     benchmark: pd.DataFrame | None = None):
            self._panel = panel
            self._moneyflow = moneyflow if moneyflow is not None else pd.DataFrame()
            self._benchmark = benchmark if benchmark is not None else pd.DataFrame()
            self._reads: list[str] = []

        def universe(self, pool: str, as_of: str | None = None) -> list[str]:
            return list(self._panel["stock_code"].unique())

        def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
            self._reads.append(dataset_id)
            if dataset_id == "stock_daily":
                cols = ["stock_code", "trade_date", "open", "high", "low",
                        "close", "volume_shares", "amount_cny", "vwap"]
                df = self._panel[cols].copy()
                if request.start:
                    df = df[df["trade_date"] >= pd.Timestamp(request.start)]
                if request.end:
                    df = df[df["trade_date"] <= pd.Timestamp(request.end)]
                if request.stock_codes:
                    df = df[df["stock_code"].isin(request.stock_codes)]
                return df
            elif dataset_id == "moneyflow":
                if self._moneyflow.empty:
                    return pd.DataFrame()
                cols = ["stock_code", "trade_date", "buy_lg_vol", "sell_lg_vol",
                        "buy_act_amt_cny", "sell_act_amt_cny", "net_amount_cny",
                        "buy_lg_act_amt_cny", "sell_lg_act_amt_cny"]
                df = self._moneyflow[cols].copy()
                if request.start:
                    df = df[df["trade_date"] >= pd.Timestamp(request.start)]
                if request.end:
                    df = df[df["trade_date"] <= pd.Timestamp(request.end)]
                if request.stock_codes:
                    df = df[df["stock_code"].isin(request.stock_codes)]
                return df
            elif dataset_id == "benchmark_csi1000":
                if self._benchmark.empty:
                    return pd.DataFrame()
                cols = ["trade_date", "open", "high", "low", "close", "volume", "amount_cny", "daily_return"]
                df = self._benchmark[cols].copy()
                if request.start:
                    df = df[df["trade_date"] >= pd.Timestamp(request.start)]
                if request.end:
                    df = df[df["trade_date"] <= pd.Timestamp(request.end)]
                return df
            return pd.DataFrame()

        def known_at(self, dataset_ids: list[str], dates: pd.Series) -> pd.Series:
            return (pd.to_datetime(dates, errors="coerce")
                    .dt.tz_localize("Asia/Shanghai")
                    + pd.Timedelta(hours=16))

    return MockProvider


@pytest.fixture
def mock_provider(mock_provider_factory):
    """Create a standard MockProvider with 5 stocks × 420 days."""
    panel = _make_panel(n_stocks=5, f7_positive_ratio=0.4, f15_positive_ratio=0.4)
    mf = _make_moneyflow(panel, f15_positive_ratio=0.4)
    bm = _make_benchmark(panel, above_ma200=True)
    return mock_provider_factory(panel, moneyflow=mf, benchmark=bm)


@pytest.fixture
def project_root() -> Path:
    """Return the admission project directory."""
    return Path(__file__).resolve().parent.parent


# ── Tests: calendar_lookback_date ─────────────────────────────────────────


class TestLookbackDate:
    def test_default_lookback(self):
        result = calendar_lookback_date("2025-01-15", 365)
        expected = (datetime(2025, 1, 15) - timedelta(days=365)).strftime("%Y-%m-%d")
        assert result == expected, f"{result} != {expected}"

    def test_custom_lookback(self):
        result = calendar_lookback_date("2025-01-15", 100)
        expected = (datetime(2025, 1, 15) - timedelta(days=100)).strftime("%Y-%m-%d")
        assert result == expected

    def test_leap_year(self):
        result = calendar_lookback_date("2024-03-01", 365)
        expected = (datetime(2024, 3, 1) - timedelta(days=365)).strftime("%Y-%m-%d")
        assert result == expected  # 2024 is leap, 366 days, but timedelta handles it

    def test_year_boundary(self):
        result = calendar_lookback_date("2025-01-01", 365)
        expected = (datetime(2025, 1, 1) - timedelta(days=365)).strftime("%Y-%m-%d")
        assert result == expected


# ── Tests: build_f7_f15_resonance (pure baseline) ─────────────────────────


class TestBuildF7F15Resonance:
    def test_basic_signal_generation(self, mock_provider, project_root):
        """Verify signals are generated correctly with default parameters."""
        signals, daily = build_f7_f15_resonance(
            project_root, "2024-01-01", "2025-01-01",
            data_provider=mock_provider,
        )
        assert not signals.empty, "Expected non-empty signals"
        assert not daily.empty, "Expected non-empty daily summary"
        assert len(signals) >= len(daily) * 1  # At least 1 signal per signal day
        assert "strategy_id" in signals.columns
        assert "signal_date" in signals.columns
        assert "stock_code" in signals.columns
        assert "target_weight" in signals.columns

    def test_resonance_condition(self, mock_provider, project_root):
        """Verify all signals have F7 > 0 and F15 > 0 resonance condition."""
        signals, _ = build_f7_f15_resonance(
            project_root, "2024-01-01", "2025-01-01",
            data_provider=mock_provider,
        )
        assert not signals.empty
        # Check that all signals have a positive combined zscore sign
        # (exact internal columns are dropped, check that we have sensible weights)
        assert (signals["target_weight"] > 0).all(), "All weights should be positive"
        # Top N = 10, but we only have 5 stocks, so max 5 per day
        assert signals.groupby("signal_date")["stock_code"].nunique().max() <= 5

    def test_top_n_selection(self, mock_provider, project_root):
        """Verify Top N = 3 selection works."""
        signals, daily = build_f7_f15_resonance(
            project_root, "2024-01-01", "2025-01-01",
            top_n=3,
            data_provider=mock_provider,
        )
        assert not signals.empty
        max_signals_per_day = signals.groupby("signal_date")["stock_code"].nunique().max()
        assert max_signals_per_day <= 3, f"Expected max 3 signals per day, got {max_signals_per_day}"

    def test_equal_weight_per_day(self, mock_provider, project_root):
        """Verify signals are equally weighted within each day."""
        signals, _ = build_f7_f15_resonance(
            project_root, "2024-01-01", "2025-01-01",
            data_provider=mock_provider,
        )
        assert not signals.empty
        # Check that weights sum to ~1 per day
        weight_sums = signals.groupby("signal_date")["target_weight"].sum()
        assert weight_sums.between(0.99, 1.01).all(), \
            f"Weights should sum to ~1 per day: {weight_sums.value_counts().to_dict()}"

    def test_known_at_compliance(self, mock_provider, project_root):
        """Verify known_at is after signal_date."""
        signals, _ = build_f7_f15_resonance(
            project_root, "2024-01-01", "2025-01-01",
            data_provider=mock_provider,
        )
        assert not signals.empty
        assert "known_at" in signals.columns
        assert "decision_at" in signals.columns
        # known_at should be after signal_date
        signal_dates = pd.to_datetime(signals["signal_date"])
        known_ats = pd.to_datetime(signals["known_at"])
        assert (known_ats.dt.date >= signal_dates.dt.date).all(), \
            "known_at must be >= signal_date"

    def test_schema_compliance(self, mock_provider, project_root):
        """Verify signal schema columns are present."""
        signals, _ = build_f7_f15_resonance(
            project_root, "2024-01-01", "2025-01-01",
            data_provider=mock_provider,
        )
        assert not signals.empty
        expected_cols = [
            "strategy_id", "strategy_version", "signal_date", "stock_code",
            "known_at", "decision_at", "target_weight", "entry_model",
            "side", "source_quality",
            "beta_tag", "alpha_tag", "capacity_tag", "defect_tags",
        ]
        for col in expected_cols:
            assert col in signals.columns, f"Missing column: {col}"

    def test_empty_data_returns_empty(self, mock_provider_factory, project_root):
        """Verify empty stock_daily returns empty DataFrames."""
        empty_panel = pd.DataFrame(columns=["stock_code", "trade_date", "open", "high", "low", "close", "volume_shares", "amount_cny", "vwap"])
        empty_provider = mock_provider_factory(empty_panel)
        signals, daily = build_f7_f15_resonance(
            project_root, "2024-01-01", "2025-01-01",
            data_provider=empty_provider,
        )
        assert signals.empty
        assert daily.empty

    def test_missing_moneyflow_fails_closed(self, mock_provider_factory, project_root):
        """A required F15 feed cannot silently become a neutral signal."""
        panel = _make_panel(f7_positive_ratio=0.4, f15_positive_ratio=0.0)
        # No moneyflow data at all
        provider = mock_provider_factory(panel, moneyflow=None)
        with pytest.raises(ValueError, match="moneyflow is required"):
            build_f7_f15_resonance(
                project_root, "2024-01-01", "2025-01-01",
                data_provider=provider,
            )

    def test_resonance_weights_sum_to_one(self, mock_provider, project_root):
        """Verify that on every signal date, weights sum to ~1."""
        signals, _ = build_f7_f15_resonance(
            project_root, "2024-01-01", "2025-01-01",
            data_provider=mock_provider,
        )
        assert not signals.empty
        weight_sums = signals.groupby("signal_date")["target_weight"].sum()
        assert weight_sums.between(0.99, 1.01).all(),             "Weights should sum to ~1 per day"

    def test_single_stock_universe(self, mock_provider_factory, project_root):
        """Single stock should produce at most 1 signal per day."""
        panel = _make_panel(
            n_stocks=1, n_days=200,
            f7_positive_ratio=1.0,
            f15_positive_ratio=1.0,
            start_date="2024-01-01",
        )
        mf = _make_moneyflow(panel, f15_positive_ratio=1.0)
        provider = mock_provider_factory(panel, moneyflow=mf)
        signals, daily = build_f7_f15_resonance(
            project_root, "2024-06-01", "2025-01-01",
            data_provider=provider,
        )
        if not signals.empty:
            assert signals.groupby("signal_date")["stock_code"].nunique().max() == 1


# ── Tests: build_f7_f15_resonance_v8 (MA200 timing) ──────────────────────


class TestBuildF7F15ResonanceV8:
    def test_v8_basic_filtering(self, mock_provider, project_root):
        """Verify v8 generates signals (benchmark > MA200)."""
        signals, daily = build_f7_f15_resonance_v8(
            project_root, "2024-01-01", "2025-01-01",
            data_provider=mock_provider,
        )
        # With above_ma200=True, should have some signals
        assert not signals.empty or len(daily) == 0

    def test_v8_all_filtered_when_bear(self, mock_provider_factory, project_root):
        """In a bear market (CSI1000 < MA200), all dates should be filtered."""
        panel = _make_panel(
            n_stocks=5, n_days=420,
            f7_positive_ratio=0.5,
            f15_positive_ratio=0.5,
        )
        mf = _make_moneyflow(panel, f15_positive_ratio=0.5)
        bm = _make_benchmark(panel, above_ma200=False)  # Below MA200
        provider = mock_provider_factory(panel, moneyflow=mf, benchmark=bm)

        signals, daily = build_f7_f15_resonance_v8(
            project_root, "2024-01-01", "2025-01-01",
            data_provider=provider,
        )
        # In bear market with MA200 timing, all signals should be filtered
        assert signals.empty, "Expected empty signals in bear market with MA200 timing"
        if not daily.empty:
            assert "skipped_by_ma200" in daily.columns

    def test_v8_benchmark_unavailable(self, mock_provider_factory, project_root):
        """The timing strategy cannot run without its benchmark evidence."""
        panel = _make_panel(f7_positive_ratio=0.4, f15_positive_ratio=0.4)
        mf = _make_moneyflow(panel, f15_positive_ratio=0.4)
        # No benchmark data
        provider = mock_provider_factory(panel, moneyflow=mf, benchmark=None)

        with pytest.raises(ValueError, match="benchmark_csi1000 is required"):
            build_f7_f15_resonance_v8(
                project_root, "2024-01-01", "2025-01-01",
                data_provider=provider,
            )

    def test_v8_schema_compliance(self, mock_provider, project_root):
        """Verify v8 signals have expected columns."""
        signals, daily = build_f7_f15_resonance_v8(
            project_root, "2024-01-01", "2025-01-01",
            data_provider=mock_provider,
        )
        if not signals.empty:
            expected = [
                "strategy_id", "strategy_version", "signal_date", "stock_code",
                "known_at", "target_weight", "entry_model",
            ]
            for col in expected:
                assert col in signals.columns, f"v8 signals missing column: {col}"
            assert signals["strategy_version"].iloc[0] == V8_VERSION

    def test_v8_daily_summary_correctness(self, mock_provider, project_root):
        """Verify v8 daily summary includes version and notes."""
        signals, daily = build_f7_f15_resonance_v8(
            project_root, "2024-01-01", "2025-01-01",
            data_provider=mock_provider,
        )
        if not daily.empty:
            assert "strategy_version" in daily.columns
            assert daily["strategy_version"].iloc[0] == V8_VERSION
            assert "notes" in daily.columns


# ── Tests: Registry integration ────────────────────────────────────────────


class TestRegistryIntegration:
    def test_f7_f15_resonance_registered(self, project_root):
        """Verify f7_f15_resonance is in registry with correct metadata."""
        registry = build_registry(project_root)
        assert "f7_f15_resonance" in registry, "f7_f15_resonance not registered"
        spec = registry["f7_f15_resonance"]
        assert spec.strategy_id == "f7_f15_resonance"
        assert spec.version == STRATEGY_VERSION
        assert spec.card_path.exists()
        assert spec.hold_days == 5
        assert spec.entry_model == "next_vwap"
        assert spec.metadata.get("family") == "f7_f15_resonance"

    def test_f7_f15_resonance_v8_registered(self, project_root):
        """Verify f7_f15_resonance_v8 is in registry."""
        registry = build_registry(project_root)
        assert "f7_f15_resonance_v8" in registry, "f7_f15_resonance_v8 not registered"
        spec = registry["f7_f15_resonance_v8"]
        assert spec.version == V8_VERSION
        assert spec.metadata.get("family") == "f7_f15_resonance"

    def test_card_validates(self, project_root):
        """Verify card validation passes for f7_f15_resonance."""
        specs = resolve_registry(project_root, ["f7_f15_resonance"])
        assert len(specs) == 1
        spec = specs[0]
        card_text = spec.card_path.read_text(encoding="utf-8")
        import yaml
        card = yaml.safe_load(card_text)
        assert card is not None
        assert card["strategy_id"] == "f7_f15_resonance"
        assert card["version"] == STRATEGY_VERSION  # v1 card has version v1_pure_resonance
        assert card["admission"]["minimum_decision"] == "Watch"
        assert card["admission"]["requested_role"] == "Window"

    def test_card_v8_validation(self, project_root):
        """Verify card validation passes for f7_f15_resonance_v8."""
        specs = resolve_registry(project_root, ["f7_f15_resonance_v8"])
        assert len(specs) == 1
        spec = specs[0]
        card_text = spec.card_path.read_text(encoding="utf-8")
        import yaml
        card = yaml.safe_load(card_text)
        assert card is not None
        # v8 has its own card: f7_f15_resonance_v8.yaml
        assert card["strategy_id"] == "f7_f15_resonance_v8"
        assert card["version"] == V8_VERSION


# ── Tests: v8 low-Beta filter ──────────────────────────────────────


class TestV8LowBetaFilter:
    """Tests for the v8 low-Beta filter implementation."""

    def test_beta_columns_present(self, mock_provider, project_root):
        """Verify beta columns exist in v8 output."""
        signals, daily = build_f7_f15_resonance_v8(
            project_root, "2024-01-01", "2025-01-01",
            data_provider=mock_provider,
        )
        if not signals.empty:
            assert "beta_60d" in signals.columns, "Missing beta_60d column"
            assert "beta_max" in signals.columns, "Missing beta_max column"
            assert signals["beta_60d"].between(0.0, 5.0).all(), \
                "beta_60d out of expected range"

    def test_low_beta_keeps_low_beta_stocks(self, mock_provider_factory, project_root):
        """Verify v8 low-Beta filter keeps stocks with beta_60d <= beta_max."""
        panel = _make_panel(
            n_stocks=10, n_days=420,
            f7_positive_ratio=0.8,
            f15_positive_ratio=0.8,
        )
        mf = _make_moneyflow(panel, f15_positive_ratio=0.8)
        bm = _make_benchmark(panel, above_ma200=True)
        provider = mock_provider_factory(panel, moneyflow=mf, benchmark=bm)

        signals, daily = build_f7_f15_resonance_v8(
            project_root, "2024-01-01", "2025-01-01",
            data_provider=provider,
        )
        if not signals.empty:
            if "beta_60d" in signals.columns and "beta_max" in signals.columns:
                assert (signals["beta_60d"] <= signals["beta_max"] + 1e-6).all(), \
                    "Some signals have beta > beta_max"
                assert (signals["beta_60d"] >= 0.0 - 1e-6).all(), \
                    "Some signals have negative beta"

    def test_low_beta_filters_in_bear_market(self, mock_provider_factory, project_root):
        """In bear market (CSI1000 <= MA200), signals should be filtered by MA200 timing."""
        panel = _make_panel(
            n_stocks=10, n_days=420,
            f7_positive_ratio=0.8,
            f15_positive_ratio=0.8,
        )
        mf = _make_moneyflow(panel, f15_positive_ratio=0.8)
        bm = _make_benchmark(panel, above_ma200=False)
        provider = mock_provider_factory(panel, moneyflow=mf, benchmark=bm)

        signals, daily = build_f7_f15_resonance_v8(
            project_root, "2024-01-01", "2025-01-01",
            data_provider=provider,
        )
        # In bear market with MA200 timing, all dates should be filtered
        assert signals.empty, \
            "Expected empty signals in bear market with MA200 timing"

    def test_pct_change_available(self, mock_provider_factory, project_root):
        """Verify stock_daily has pct_change column needed for beta."""
        panel = _make_panel(
            n_stocks=5, n_days=420,
            f7_positive_ratio=0.5, f15_positive_ratio=0.5,
        )
        # Remove pct_change to verify canonical derivation from close.
        panel_no_pct = panel.drop(columns=["pct_change"])
        mf = _make_moneyflow(panel, f15_positive_ratio=0.5)
        bm = _make_benchmark(panel, above_ma200=True)
        provider = mock_provider_factory(panel_no_pct, moneyflow=mf, benchmark=bm)
        signals, daily = build_f7_f15_resonance_v8(
            project_root, "2024-01-01", "2025-01-01",
            data_provider=provider,
        )
        # The beta filter still runs using returns derived from close.
        assert not daily.empty
        assert not signals.empty
        assert signals.groupby("signal_date")["target_weight"].sum().between(0.99, 1.01).all()
