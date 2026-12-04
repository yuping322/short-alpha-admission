"""Tests for the Rolling IC Fusion v5-clean strategy (rolling_ic_fusion.py).

Coverage:
- Default build with mock provider (synthetic data)
- Empty panel handling
- Top N parameter override
- Missing industry data fail-closed behavior
- Signal schema validation
- PIT compliance (known_at)
- Edge cases (single stock, missing columns)
"""

from __future__ import annotations

from pathlib import Path
import warnings

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission_extensions.strategies.factor_utils import (
    cross_sectional_standardize,
    daily_rank_ic,
    percentage_to_decimal,
    rolling_amount_factor,
    rolling_low_volatility_factor,
    rolling_reversal_factor,
)
from short_alpha_admission_extensions.strategies.rolling_ic_fusion import (
    STRATEGY_VERSION, _volatility_risk_control, build_rolling_ic_fusion,
)

# ── Fixtures ────────────────────────────────────────────────────────────────

N_STOCKS = 60
N_DAYS = 120


@pytest.fixture
def synthetic_panel() -> pd.DataFrame:
    """Create 120 trading days × 60 stocks of synthetic price data."""
    np.random.seed(42)
    stocks = [f"stock_{i:04d}" for i in range(N_STOCKS)]
    base_prices = np.cumprod(1 + np.random.randn(N_DAYS, N_STOCKS) * 0.02, axis=0)
    base_prices[base_prices < 0.5] = 0.5
    dates = pd.bdate_range("2024-01-01", periods=N_DAYS)
    rows = []
    for si, s in enumerate(stocks):
        for di, d in enumerate(dates):
            p = base_prices[di, si]
            rows.append({
                "stock_code": s,
                "trade_date": d,
                "open": p,
                "high": p * 1.02,
                "low": p * 0.98,
                "close": p,
                "volume_shares": 1_000_000 + int(500_000 * np.random.randn()),
                "amount_cny": p * 1_000_000,
                "vwap": p * 0.995,
                "pct_change": np.random.randn() * 0.5,
                "circ_mv_cny": 5e9 + np.random.randn() * 1e8,
                "turnover_rate_f_pct": 2.0 + np.random.rand() * 5,
            })
    return pd.DataFrame(rows).sort_values(["stock_code", "trade_date"]).reset_index(drop=True)


@pytest.fixture
def mock_provider(synthetic_panel: pd.DataFrame) -> MarketDataProvider:
    """Mock provider returning synthetic data."""

    class MockProvider(MarketDataProvider):
        def __init__(self, panel: pd.DataFrame):
            self._panel = panel
            self._reads: list[str] = []

        def universe(self, pool: str, as_of: str | None = None) -> list[str]:
            return list(self._panel["stock_code"].unique())

        def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
            self._reads.append(dataset_id)
            if dataset_id == "stock_daily":
                cols = ["stock_code", "trade_date", "open", "high", "low", "close",
                        "volume_shares", "amount_cny", "vwap", "pct_change"]
                return self._panel[cols].copy() if all(c in self._panel.columns for c in cols) else self._panel.copy()
            elif dataset_id == "daily_basic":
                return self._panel[["stock_code", "trade_date", "circ_mv_cny", "turnover_rate_f_pct"]].copy()
            elif dataset_id == "industry_pit":
                inds = {s: f"ind_{i % 6}" for i, s in enumerate(self._panel["stock_code"].unique())}
                rows = []
                for _, r in self._panel.iterrows():
                    rows.append({"stock_code": r["stock_code"], "trade_date": r["trade_date"],
                                 "industry_l2": inds[r["stock_code"]]})
                return pd.DataFrame(rows)
            elif dataset_id in ("stk_limit",):
                rows = []
                for _, r in self._panel.iterrows():
                    rows.append({"stock_code": r["stock_code"], "trade_date": r["trade_date"],
                                 "up_limit": r["close"] * 1.1, "down_limit": r["close"] * 0.9})
                return pd.DataFrame(rows)
            elif dataset_id in ("benchmark_zz500", "benchmark_csi1000", "index.csi1000_daily"):
                dates = sorted(self._panel["trade_date"].unique())
                return pd.DataFrame({"trade_date": dates, "close": 5000.0 + np.cumsum(np.random.randn(len(dates))),
                                      "daily_return": np.random.randn(len(dates)) * 0.01})
            elif dataset_id == "stock_basic":
                codes = self._panel["stock_code"].unique()
                return pd.DataFrame({"stock_code": codes, "is_st_static": [False] * len(codes)})
            elif dataset_id in ("st_flags_pit",):
                return pd.DataFrame(columns=["stock_code", "trade_date", "is_st_pit"])
            return pd.DataFrame()

        def known_at(self, dataset_ids: list[str], dates: pd.Series) -> pd.Series:
            if dates.empty:
                return pd.Series(dtype=str)
            return pd.Series(
                pd.to_datetime(dates).map(lambda d: f"{d.date()}T18:00:00+08:00"),
                index=dates.index,
            )

    return MockProvider(synthetic_panel)


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    """Provide a clean temp project root (no benchmark parquet, vol control defaults to 1.0)."""
    return tmp_path


# ── Unit Tests ─────────────────────────────────────────────────────────────

class TestFactorFunctions:
    """Test individual factor computation functions."""

    def test_pct_to_decimal(self):
        result = percentage_to_decimal(pd.Series([1.5, -2.0, 0.0]))
        assert result.iloc[0] == 0.015
        assert result.iloc[1] == -0.020
        assert result.iloc[2] == 0.0

    def test_compute_f1_amount(self, synthetic_panel):
        result = rolling_amount_factor(synthetic_panel)
        assert len(result) == len(synthetic_panel)
        assert result.dtype == float
        assert result.isna().sum() <= len(synthetic_panel)  # some NaN due to rolling

    def test_compute_f2_mom20(self, synthetic_panel):
        result = rolling_reversal_factor(synthetic_panel)
        assert len(result) == len(synthetic_panel)
        assert result.dtype == float

    def test_compute_f3_lowvol_20(self, synthetic_panel):
        result = rolling_low_volatility_factor(synthetic_panel)
        assert len(result) == len(synthetic_panel)
        assert result.dtype == float

    def test_cross_sectional_zscore(self):
        series = pd.Series([1.0, 2.0, 3.0, 10.0, 20.0])
        group = pd.Series(["a", "a", "a", "b", "b"])
        result = cross_sectional_standardize(series, group)
        assert len(result) == 5
        assert not result.isna().any()
        assert abs(result.iloc[:3].mean()) < 1e-10  # group a should be centered
        assert abs(result.iloc[3:].mean()) < 1e-10  # group b should be centered

    def test_rank_ic_constant_cross_section_is_neutral_without_warning(self):
        dates = pd.date_range("2024-01-01", periods=2, freq="D")
        frame = pd.DataFrame({
            "trade_date": [d for d in dates for _ in range(30)],
            "factor": 1.0,
            "fwd_ret": np.tile(np.arange(30, dtype=float), 2),
        })
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            result = daily_rank_ic(frame, ["factor"], min_stocks=30)
        assert result["factor"].eq(0.0).all()


class TestBuildRollingICFusion:
    """Test build_rolling_ic_fusion with mock provider."""

    def test_default_build(self, mock_provider, project_root):
        signals, daily = build_rolling_ic_fusion(
            project_root, "2024-01-01", "2024-05-30",
            data_provider=mock_provider,
        )
        assert not signals.empty, "Expected non-empty signals"
        assert not daily.empty, "Expected non-empty daily summary"
        assert "signal_date" in signals.columns
        assert "stock_code" in signals.columns
        assert "target_weight" in signals.columns
        assert "strategy_id" in daily.columns
        assert daily["strategy_id"].iloc[0] == "rolling_ic_fusion_v5_clean"
        assert daily["strategy_version"].iloc[0] == STRATEGY_VERSION
        # Verify known_at is present
        assert "known_at" in signals.columns
        assert signals["known_at"].notna().all()

    def test_signal_schema(self, mock_provider, project_root):
        """Verify signals match expected schema columns."""
        signals, daily = build_rolling_ic_fusion(
            project_root, "2024-01-01", "2024-05-30",
            data_provider=mock_provider,
        )
        expected_cols = {
            "signal_date", "stock_code", "target_weight",
            "strategy_id", "strategy_version", "source_quality",
            "known_at", "decision_at", "hold_days",
        }
        assert expected_cols.issubset(set(signals.columns)), (
            f"Missing columns: {expected_cols - set(signals.columns)}"
        )
        assert "beta_tag" in signals.columns

    def test_daily_summary(self, mock_provider, project_root):
        """Verify daily summary has expected shape."""
        signals, daily = build_rolling_ic_fusion(
            project_root, "2024-01-01", "2024-05-30",
            data_provider=mock_provider,
        )
        assert "n_names" in daily.columns
        # Each date should have <= 50 (default top_n) names
        assert daily["n_names"].max() <= 50

    def test_empty_panel(self, project_root):
        """Verify graceful handling of empty data."""
        class EmptyProvider(MarketDataProvider):
            def universe(self, pool, as_of=None):
                return []
            def read(self, dataset_id, request):
                return pd.DataFrame()
            def known_at(self, dataset_ids, dates):
                return pd.Series(dtype=str)

        signals, daily = build_rolling_ic_fusion(
            project_root, "2024-01-01", "2024-05-30",
            data_provider=EmptyProvider(),
        )
        assert signals.empty
        assert daily.empty

    def test_top_n_override(self, mock_provider, project_root):
        """Verify top_n parameter reduces selection."""
        signals, daily = build_rolling_ic_fusion(
            project_root, "2024-01-01", "2024-05-30",
            top_n=5, data_provider=mock_provider,
        )
        if not signals.empty:
            max_per_day = signals.groupby("signal_date")["stock_code"].nunique().max()
            assert max_per_day <= 5, f"Expected max 5 names per day, got {max_per_day}"

    def test_missing_industry_fails_closed(self, synthetic_panel, project_root):
        class NoIndProvider(MarketDataProvider):
            def __init__(self, panel):
                self._panel = panel
            def universe(self, pool, as_of=None):
                return list(self._panel["stock_code"].unique())
            def read(self, dataset_id, request):
                if dataset_id == "industry_pit":
                    return pd.DataFrame()
                elif dataset_id == "stock_daily":
                    cols = ["stock_code", "trade_date", "open", "high", "low", "close",
                            "volume_shares", "amount_cny", "vwap", "pct_change"]
                    return self._panel[cols].copy() if all(c in self._panel.columns for c in cols) else self._panel.copy()
                elif dataset_id == "daily_basic":
                    return self._panel[["stock_code", "trade_date", "circ_mv_cny", "turnover_rate_f_pct"]].copy()
                elif dataset_id in ("st_flags_pit",):
                    return pd.DataFrame(columns=["stock_code", "trade_date", "is_st_pit"])
                elif dataset_id == "stock_basic":
                    codes = self._panel["stock_code"].unique()
                    return pd.DataFrame({"stock_code": codes, "is_st_static": [False] * len(codes)})
                return pd.DataFrame()
            def known_at(self, dataset_ids, dates):
                return pd.Series(dtype=str) if dates.empty else pd.Series(
                    pd.to_datetime(dates).map(lambda d: f"{d.date()}T18:00:00+08:00"),
                    index=dates.index,
                )

        with pytest.raises(ValueError, match="industry_pit is required"):
            build_rolling_ic_fusion(
                project_root, "2024-01-01", "2024-05-30",
                data_provider=NoIndProvider(synthetic_panel),
            )

    def test_single_stock(self, synthetic_panel, project_root):
        """Very small panel."""
        small = synthetic_panel[synthetic_panel["stock_code"] == synthetic_panel["stock_code"].iloc[0]].copy()
        class SingleStockProvider(MarketDataProvider):
            def universe(self, pool, as_of=None):
                return small["stock_code"].unique().tolist()
            def read(self, dataset_id, request):
                if dataset_id == "stock_daily":
                    cols = ["stock_code", "trade_date", "open", "high", "low", "close",
                            "volume_shares", "amount_cny", "vwap", "pct_change"]
                    return small[cols].copy() if all(c in small.columns for c in cols) else small.copy()
                elif dataset_id == "daily_basic":
                    return small[["stock_code", "trade_date", "circ_mv_cny", "turnover_rate_f_pct"]].copy()
                elif dataset_id == "industry_pit":
                    rows = [{"stock_code": r["stock_code"], "trade_date": r["trade_date"],
                             "industry_l2": "ind_0"} for _, r in small.iterrows()]
                    return pd.DataFrame(rows)
                elif dataset_id == "benchmark_zz500":
                    dates = sorted(small["trade_date"].unique())
                    return pd.DataFrame({"trade_date": dates, "close": np.arange(len(dates)) + 5000.0})
                elif dataset_id == "stock_basic":
                    codes = small["stock_code"].unique()
                    return pd.DataFrame({"stock_code": codes, "is_st_static": [False] * len(codes)})
                return pd.DataFrame()
            def known_at(self, dataset_ids, dates):
                return pd.Series(dtype=str) if dates.empty else pd.Series(
                    pd.to_datetime(dates).map(lambda d: f"{d.date()}T18:00:00+08:00"),
                    index=dates.index,
                )

        signals, daily = build_rolling_ic_fusion(
            project_root, "2024-01-01", "2024-05-30",
            data_provider=SingleStockProvider(),
        )
        # Single stock should still produce valid signals
        assert not signals.empty or not daily.empty
        if not signals.empty:
            assert signals["stock_code"].nunique() == 1

    def test_volatility_control_is_invariant_to_future_observations(self):
        dates = pd.bdate_range("2024-01-01", periods=80)
        returns = pd.Series(np.linspace(-0.02, 0.02, len(dates)), index=dates)
        cutoff = dates[59]

        before = _volatility_risk_control(returns.loc[:cutoff], [cutoff])
        altered_future = pd.concat([
            returns.loc[:cutoff],
            pd.Series(0.5, index=dates[60:]),
        ])
        after = _volatility_risk_control(altered_future, [cutoff])

        assert before == after

    def test_signal_weights_sum_to_one(self, mock_provider, project_root):
        """Verify target weights sum to active volatility-controlled gross exposure per date."""
        signals, daily = build_rolling_ic_fusion(
            project_root, "2024-01-01", "2024-05-30",
            data_provider=mock_provider,
        )
        if not signals.empty:
            weight_sums = signals.groupby("signal_date")["target_weight"].sum()
            assert weight_sums.between(0.24, 1.01).all(), (
                f"Expected weights in [0.25, 1.0] per date, got: {weight_sums.describe()}"
            )
            valid_tiers = (
                weight_sums.sub(1.0).abs().lt(1e-6)
                | weight_sums.sub(0.75).abs().lt(1e-6)
                | weight_sums.sub(0.50).abs().lt(1e-6)
                | weight_sums.sub(0.25).abs().lt(1e-6)
            )
            assert valid_tiers.all(), f"Unexpected gross exposure tiers: {weight_sums.unique()}"


class TestPITCompliance:
    """Test point-in-time compliance of signals."""

    def test_known_at_not_in_future(self, mock_provider, project_root):
        from short_alpha_admission.data.pit import validate_known_at

        signals, daily = build_rolling_ic_fusion(
            project_root, "2024-01-01", "2024-05-30",
            data_provider=mock_provider,
        )
        if not signals.empty:
            violations = validate_known_at(signals)
            assert violations.empty, f'PIT violations found: {violations.to_dict("records")}'
        # If signals is empty, there's nothing to validate — that's OK for a synthetic fixture


class TestRegistryIntegration:
    """Test integration with the admission system registry."""

    def test_registry_entry_resolves(self):
        from pathlib import Path
        from short_alpha_admission.plugins.registry import resolve_registry

        project_root = Path(__file__).resolve().parent.parent
        specs = resolve_registry(project_root, strategy_ids=["rolling_ic_fusion_v5_clean"])
        assert len(specs) == 1
        assert specs[0].strategy_id == "rolling_ic_fusion_v5_clean"
        assert specs[0].version == STRATEGY_VERSION
        assert specs[0].role == "Window"
        assert specs[0].hold_days == 5
        assert specs[0].card_path.exists()

    def test_registry_card_validation_passes(self):
        from pathlib import Path
        from short_alpha_admission.plugins.registry import resolve_registry

        project_root = Path(__file__).resolve().parent.parent
        specs = resolve_registry(project_root, strategy_ids=["rolling_ic_fusion_v5_clean"])
        assert len(specs) == 1
        assert specs[0].card_path.name == "rolling_ic_fusion_v5_clean.yaml"

    def test_builder_is_callable(self):
        from short_alpha_admission_extensions.strategies.rolling_ic_fusion import build_rolling_ic_fusion
        import inspect
        assert inspect.isfunction(build_rolling_ic_fusion)
        sig = inspect.signature(build_rolling_ic_fusion)
        assert "data_provider" in sig.parameters


class TestNonDefaultParameters:
    """Test non-default parameter configurations."""

    def test_longer_timeframe(self, mock_provider, project_root):
        """Verify longer timeframe still produces valid output."""
        signals, daily = build_rolling_ic_fusion(
            project_root, "2024-01-01", "2024-06-15",
            data_provider=mock_provider,
        )
        assert not signals.empty
        assert not daily.empty

    def test_explicit_pool(self, mock_provider, project_root):
        """Verify pool parameter doesn't break."""
        signals, daily = build_rolling_ic_fusion(
            project_root, "2024-01-01", "2024-05-30",
            pool="csi1000",
            data_provider=mock_provider,
        )
        assert not signals.empty or not daily.empty
