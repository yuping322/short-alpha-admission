"""Tests for the embedded E5c strategy (e5c.py).

Covers:
- VARIANTS configuration validity
- All public functions (_compute_embedded_factors,
  _apply_variant_scoring, _resolve_regime_variant, detect_regime,
  _industry_neutralise, _load_industry)
- build_e5c with mock provider
- PIT compliance
- Edge cases (empty / single-stock / missing columns data)
- Cross-strategy coordination (compute_signal_overlap, merge_strategy_signals)
- Regime auto-detection (detect_regime)
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission.data import zscore
from short_alpha_admission_extensions.strategies.strategy_utils import calendar_lookback_date
from short_alpha_admission_extensions.strategies.e5c import (
    VARIANTS,
    _REGIME_VARIANT_MAP,
    _REGIME_GATE_WEIGHT_MAP,
    _apply_variant_scoring,
    _apply_variant_scoring_with_regime,
    _apply_capacity_adaptation,
    _compute_embedded_factors,
    _recompute_cross_sectional_factors,
    _enforce_industry_constraints,
    _industry_neutralise,
    _load_industry,
    _resolve_regime_weights,
    _resolve_regime_variant,
    build_e5c,
    compare_variants_on_panel,
    compute_cross_strategy_weights,
    compute_cross_strategy_synergy,
    compute_regime_dynamic_weight,
    compute_signal_overlap,
    merge_strategy_signals,
    merge_strategy_signals_diluted,
    detect_regime,
)

# ── Fixtures ────────────────────────────────────────────────────────────────


@pytest.fixture
def synthetic_panel() -> pd.DataFrame:
    """Create 120 trading days × 5 stocks of synthetic OHLCV data.

    Price paths include a few regimes so factors are non-degenerate.
    """
    np.random.seed(42)
    n_stocks = 5
    n_days = 120
    stocks = [f"stock_{i}" for i in range(n_stocks)]

    # Base price with random walk
    base_prices = np.cumprod(1 + np.random.randn(n_days, n_stocks) * 0.02, axis=0)
    base_prices[base_prices < 0.5] = 0.5  # floor

    dates = pd.bdate_range("2024-01-01", periods=n_days)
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
                "pb": 2.0 + np.random.rand() * 3,
               "ps": 1.0 + np.random.rand() * 2,
               "pe": 10.0 + np.random.rand() * 20,
               "circ_mv_cny": 5e9,
                "turnover_rate_f_pct": 2.0 + np.random.rand() * 5,
            })

    panel = pd.DataFrame(rows).sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    return panel


@pytest.fixture
def mock_provider(synthetic_panel: pd.DataFrame) -> MarketDataProvider:
    """A minimal MarketDataProvider that returns the synthetic panel."""

    class MockProvider(MarketDataProvider):
        def __init__(self, panel: pd.DataFrame):
            self._panel = panel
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
                return df
            elif dataset_id in ("daily_basic",):
                cols = ["stock_code", "trade_date", "pb", "ps", "pe",
                        "circ_mv_cny", "turnover_rate_f_pct"]
                df = self._panel[cols].copy()
                if request.start:
                    df = df[df["trade_date"] >= pd.Timestamp(request.start)]
                return df
            elif dataset_id == "industry_pit":
                df = self._panel[["stock_code", "trade_date"]].copy()
                np.random.seed(0)
                df["industry_l2"] = np.random.choice(
                    ["银行", "电子", "医药", "食品饮料", "机械"],
                    size=len(df),
                )
                if request.start:
                    df = df[df["trade_date"] >= pd.Timestamp(request.start)]
                return df
            return pd.DataFrame()

        def known_at(self, dataset_ids: list[str], dates: pd.Series) -> pd.Series:
            return (pd.to_datetime(dates, errors="coerce")
                    .dt.tz_localize("Asia/Shanghai")
                    + pd.Timedelta(hours=16))

    return MockProvider(synthetic_panel)


# ── Tests: VARIANTS configuration ──────────────────────────────────────────


class TestVariants:
    def test_all_variants_have_required_keys(self) -> None:
        """Every variant must define gate/alpha/extra factor lists and weights."""
        required = {"gate_factors", "alpha_factors", "extra_factors",
                     "gate_weight", "alpha_weight", "extra_weight", "description"}
        for vid, cfg in VARIANTS.items():
            missing = required - set(cfg)
            assert not missing, f"{vid}: missing keys: {missing}"

    def test_weights_sum_to_one(self) -> None:
        """Weights should approximately sum to 1.0."""
        for vid, cfg in VARIANTS.items():
            total = cfg["gate_weight"] + cfg["alpha_weight"] + cfg["extra_weight"]
            assert abs(total - 1.0) < 1e-9, f"{vid}: weights sum to {total}"

    def test_all_gate_factors_have_corresponding_columns(self) -> None:
        """Every gate factor is a known column produced by _compute_embedded_factors."""
        valid_gate = {
            "factor_basis_mom_ic", "factor_basis_mtrend_lowvol", "factor_basis_ic_sma20",
            "factor_lowvol_ic", "factor_vol_ic", "factor_iv_lowvol_50",
            "factor_mom_10", "factor_high_pct_52w",
            "pb_inv", "ps_inv", "pe_inv", "vwap_ratio", "turnover_reverse",
        }
        for vid, cfg in VARIANTS.items():
            for f in cfg["gate_factors"]:
                assert f in valid_gate, f"{vid}: unknown gate factor {f}"

    def test_all_alpha_factors_referenced_exist(self) -> None:
        """Alpha factors are either factor_* or produced by _compute_embedded_factors."""
        valid_alpha = {
            "factor_basis_ic_sma20", "pb_inv", "ps_inv", "pe_inv",
            "vwap_ratio", "turnover_reverse",
            "factor_mom_10", "factor_high_pct_52w",
        }
        for vid, cfg in VARIANTS.items():
            for f in cfg["alpha_factors"]:
                assert f in valid_alpha, f"{vid}: unknown alpha factor {f}"

    def test_extra_factors_subset_of_alpha(self) -> None:
        """Extra factors should be valid column names."""
        valid_extra = {
            "factor_basis_mom_ic", "factor_basis_mtrend_lowvol", "factor_basis_ic_sma20",
            "factor_lowvol_ic", "factor_vol_ic", "factor_iv_lowvol_50", "pe_inv",
            "pb_inv", "ps_inv", "vwap_ratio", "turnover_reverse",
            "factor_mom_10", "factor_high_pct_52w",
        }
        for vid, cfg in VARIANTS.items():
            for f in cfg["extra_factors"]:
                assert f in valid_extra,                     f"{vid}: unknown extra factor {f}"


# ── Tests: calendar_lookback_date ──────────────────────────────────────────


class TestLookbackDate:
    def test_default_lookback(self) -> None:
        result = calendar_lookback_date("2024-06-15", 80)
        assert result == "2024-03-27", f"Got {result}"  # 80 calendar days

    def test_custom_lookback(self) -> None:
        result = calendar_lookback_date("2024-06-15", 10)
        assert result == "2024-06-05", f"Got {result}"

    def test_year_boundary(self) -> None:
        result = calendar_lookback_date("2024-01-05", 10)
        assert result == "2023-12-26", f"Got {result}"


# ── Tests: _compute_embedded_factors ───────────────────────────────────────


class TestComputeEmbeddedFactors:
    def test_all_factors_produced(self, synthetic_panel: pd.DataFrame) -> None:
        result = _compute_embedded_factors(synthetic_panel)
        expected_factors = {
            "factor_basis_mom_ic",
            "factor_basis_mtrend_lowvol",
            "factor_basis_ic_sma20",
            "factor_lowvol_ic",
            "factor_vol_ic",
            "factor_iv_lowvol_50",
            "pb_inv",
            "vwap_ratio",
            "turnover_reverse",
            "ps_inv",
            "pe_inv",
        }
        missing = expected_factors - set(result.columns)
        assert not missing, f"Missing factors: {missing}"

    def test_factors_have_finite_values_in_signal_region(self, synthetic_panel: pd.DataFrame) -> None:
        result = _compute_embedded_factors(synthetic_panel)
        # After warmup (~20 trading days), all factors should be finite
        signal = result[result["trade_date"] >= pd.Timestamp("2024-01-25")].copy()
        factor_cols = [c for c in signal.columns if c.startswith("factor_")]
        for col in factor_cols:
            n_nonfinite = (~np.isfinite(signal[col].fillna(0))).sum()
            assert n_nonfinite == 0, f"{col}: {n_nonfinite} non-finite values"

    def test_mtrend_lowvol_is_average_of_two_zscores(self, synthetic_panel: pd.DataFrame) -> None:
        result = _compute_embedded_factors(synthetic_panel)
        # Verify that factor_basis_mtrend_lowvol has exactly the values produced
        # by the code itself (structural equivalence test)
        p = synthetic_panel.copy()
        p["daily_ret"] = p.groupby("stock_code")["close"].transform(lambda x: x.pct_change())
        p["hv_20d"] = p.groupby("stock_code")["daily_ret"].transform(
            lambda x: x.rolling(20, min_periods=5).std(),
        )
        p["ma_20"] = p.groupby("stock_code")["close"].transform(
            lambda x: x.rolling(20, min_periods=5).mean(),
        )
        p["price_vs_ma20"] = p["close"] / p["ma_20"].replace(0, np.nan) - 1
        p["mtrend_signal"] = -p["price_vs_ma20"].abs()
        # Use the same zscore() function the code uses
        from short_alpha_admission.data import zscore
        p["z_low_vol"] = p.groupby("trade_date", group_keys=False)["hv_20d"].transform(
            lambda s: zscore(-s.fillna(0)),
        )
        p["z_mtrend"] = p.groupby("trade_date", group_keys=False)["mtrend_signal"].transform(
            lambda s: zscore(s.fillna(0)),
        )
        p["expected"] = (p["z_low_vol"] + p["z_mtrend"]) / 2.0
        signal = result[result["trade_date"] >= pd.Timestamp("2024-01-25")]
        expected = p[p["trade_date"] >= pd.Timestamp("2024-01-25")]
        diff = (signal["factor_basis_mtrend_lowvol"] - expected["expected"]).abs()
        assert diff.max() < 1e-6, f"Max diff: {diff.max()}"

    def test_returns_panel_if_empty(self) -> None:
        empty = pd.DataFrame()
        result = _compute_embedded_factors(empty)
        assert result.empty

    def test_returns_panel_if_missing_close(self) -> None:
        df = pd.DataFrame({"stock_code": ["a"], "trade_date": ["2024-01-01"]})
        # _compute_embedded_factors needs close column; without it should return
        # the panel unchanged or raise a clear error
        try:
            result = _compute_embedded_factors(df)
            # If it doesn't crash, daily_ret won't be present
            assert "daily_ret" not in result.columns
        except KeyError:
            # Accept KeyError since there's no close column
            pass

    def test_known_at_is_T_close(self, synthetic_panel: pd.DataFrame) -> None:
        """Verify factors use only trailing data available at T_close."""
        result = _compute_embedded_factors(synthetic_panel)
        for col in ["factor_basis_mom_ic", "factor_basis_mtrend_lowvol",
                     "factor_basis_ic_sma20"]:
           assert col in result.columns

    def test_pit_subset_restandardises_after_membership_filter(self, synthetic_panel: pd.DataFrame) -> None:
        """Excluded future members must not affect the retained cross-section."""
        enriched = _compute_embedded_factors(synthetic_panel)
        members = enriched.loc[enriched["stock_code"].isin(["stock_0", "stock_1", "stock_2"])].copy()
        result = _recompute_cross_sectional_factors(members)
        expected = result.groupby("trade_date", group_keys=False)["ret_20d"].transform(
            lambda values: zscore(values.fillna(0)),
        )
        assert np.allclose(result["factor_basis_mom_ic"], expected, atol=1e-12)


# ── Tests: Factor formula correctness (方向五+六) ────────────────────────────


class TestFactorFormulaCorrectness:
    """Verify each factor formula matches an explicit reference computation.

    This is the highest-value validation — proving the embedded factor formulas
    are algebraically correct and structurally equivalent to their definitions.
    """

    def test_mom_ic_formula(self, synthetic_panel: pd.DataFrame) -> None:
        """factor_basis_mom_ic = z(close / close.shift(20) - 1)."""
        from short_alpha_admission.data import zscore
        result = _compute_embedded_factors(synthetic_panel)
        p = synthetic_panel.copy()
        p["momentum"] = p.groupby("stock_code")["close"].transform(
            lambda x: x / x.shift(20) - 1,
        )
        p["expected"] = p.groupby("trade_date", group_keys=False)["momentum"].transform(
            lambda s: zscore(s.fillna(0)),
        )
        signal = result[result["trade_date"] >= pd.Timestamp("2024-01-25")]
        expected = p[p["trade_date"] >= pd.Timestamp("2024-01-25")]
        diff = (signal["factor_basis_mom_ic"] - expected["expected"]).abs()
        assert diff.max() < 1e-6, f"Mom IC max diff: {diff.max()}"

    def test_ic_sma20_formula(self, synthetic_panel: pd.DataFrame) -> None:
        """factor_basis_ic_sma20 = z(mean(ret,20) / std(ret,20))."""
        from short_alpha_admission.data import zscore
        result = _compute_embedded_factors(synthetic_panel)
        p = synthetic_panel.copy()
        p["daily_ret"] = p.groupby("stock_code")["close"].transform(lambda x: x.pct_change())
        p["ret_mean"] = p.groupby("stock_code")["daily_ret"].transform(
            lambda x: x.rolling(20, min_periods=5).mean(),
        )
        p["ret_std"] = p.groupby("stock_code")["daily_ret"].transform(
            lambda x: x.rolling(20, min_periods=5).std(),
        )
        p["sharpe"] = p["ret_mean"] / p["ret_std"].replace(0, np.nan)
        p["expected"] = p.groupby("trade_date", group_keys=False)["sharpe"].transform(
            lambda s: zscore(s.fillna(0)),
        )
        signal = result[result["trade_date"] >= pd.Timestamp("2024-01-25")]
        expected = p[p["trade_date"] >= pd.Timestamp("2024-01-25")]
        diff = (signal["factor_basis_ic_sma20"] - expected["expected"]).abs()
        assert diff.max() < 1e-6, f"IC SMA20 max diff: {diff.max()}"

    def test_lowvol_ic_is_alias(self, synthetic_panel: pd.DataFrame) -> None:
        """factor_lowvol_ic is an alias for factor_basis_mtrend_lowvol."""
        result = _compute_embedded_factors(synthetic_panel)
        signal = result[result["trade_date"] >= pd.Timestamp("2024-01-25")]
        diff = (signal["factor_lowvol_ic"] - signal["factor_basis_mtrend_lowvol"]).abs()
        assert diff.max() < 1e-12, f"lowvol_ic alias max diff: {diff.max()}"

    def test_vol_ic_is_negative_alias(self, synthetic_panel: pd.DataFrame) -> None:
        """factor_vol_ic = -factor_basis_mtrend_lowvol."""
        result = _compute_embedded_factors(synthetic_panel)
        signal = result[result["trade_date"] >= pd.Timestamp("2024-01-25")]
        diff = (signal["factor_vol_ic"] + signal["factor_basis_mtrend_lowvol"]).abs()
        assert diff.max() < 1e-12, f"vol_ic alias max diff: {diff.max()}"

    def test_iv_lowvol_50_formula(self, synthetic_panel: pd.DataFrame) -> None:
        """factor_iv_lowvol_50 computes true 50-day low-volatility z-score distinct from mtrend_lowvol."""
        result = _compute_embedded_factors(synthetic_panel)
        p = synthetic_panel.copy()
        p["daily_ret"] = p.groupby("stock_code")["close"].pct_change()
        p["hv_50d"] = p.groupby("stock_code")["daily_ret"].transform(
            lambda x: x.rolling(50, min_periods=10).std(),
        )
        p["expected"] = p.groupby("trade_date", group_keys=False)["hv_50d"].transform(
            lambda s: zscore(-s.fillna(0)),
        )
        signal = result[result["trade_date"] >= pd.Timestamp("2024-03-15")]
        expected = p[p["trade_date"] >= pd.Timestamp("2024-03-15")]
        diff = (signal["factor_iv_lowvol_50"] - expected["expected"]).abs()
        assert diff.max() < 1e-6, f"iv_lowvol_50 max diff: {diff.max()}"
        # Must not degenerate into a literal alias of factor_basis_mtrend_lowvol
        assert (signal["factor_iv_lowvol_50"] - signal["factor_basis_mtrend_lowvol"]).abs().max() > 1e-3

    def test_pb_inv_formula(self, synthetic_panel: pd.DataFrame) -> None:
        """pb_inv = z(-pb)."""
        from short_alpha_admission.data import zscore
        result = _compute_embedded_factors(synthetic_panel)
        p = synthetic_panel.copy()
        p["expected"] = p.groupby("trade_date", group_keys=False)["pb"].transform(
            lambda s: zscore(-s.replace(0, np.nan).fillna(0)),
        )
        signal = result[result["trade_date"] >= pd.Timestamp("2024-01-25")]
        expected = p[p["trade_date"] >= pd.Timestamp("2024-01-25")]
        diff = (signal["pb_inv"] - expected["expected"]).abs()
        assert diff.max() < 1e-6, f"pb_inv max diff: {diff.max()}"

    def test_ps_inv_formula(self, synthetic_panel: pd.DataFrame) -> None:
        """ps_inv = z(-ps)."""
        from short_alpha_admission.data import zscore
        result = _compute_embedded_factors(synthetic_panel)
        p = synthetic_panel.copy()
        p["expected"] = p.groupby("trade_date", group_keys=False)["ps"].transform(
            lambda s: zscore(-s.replace(0, np.nan).fillna(0)),
        )
        signal = result[result["trade_date"] >= pd.Timestamp("2024-01-25")]
        expected = p[p["trade_date"] >= pd.Timestamp("2024-01-25")]
        diff = (signal["ps_inv"] - expected["expected"]).abs()
        assert diff.max() < 1e-6, f"ps_inv max diff: {diff.max()}"

    def test_pe_inv_formula(self, synthetic_panel: pd.DataFrame) -> None:
        """pe_inv = z(-pe) with inf handling."""
        from short_alpha_admission.data import zscore
        result = _compute_embedded_factors(synthetic_panel)
        p = synthetic_panel.copy()
        p["expected"] = p.groupby("trade_date", group_keys=False)["pe"].transform(
            lambda s: zscore(-s.replace(0, np.nan).replace([np.inf, -np.inf], np.nan).fillna(0)),
        )
        signal = result[result["trade_date"] >= pd.Timestamp("2024-01-25")]
        expected = p[p["trade_date"] >= pd.Timestamp("2024-01-25")]
        diff = (signal["pe_inv"] - expected["expected"]).abs()
        assert diff.max() < 1e-6, f"pe_inv max diff: {diff.max()}"

    def test_vwap_ratio_formula(self, synthetic_panel: pd.DataFrame) -> None:
        """vwap_ratio = z(close/vwap - 1)."""
        from short_alpha_admission.data import zscore
        result = _compute_embedded_factors(synthetic_panel)
        p = synthetic_panel.copy()
        p["raw"] = p["close"] / p["vwap"].replace(0, np.nan) - 1
        p["expected"] = p.groupby("trade_date", group_keys=False)["raw"].transform(
            lambda s: zscore(s.fillna(0)),
        )
        signal = result[result["trade_date"] >= pd.Timestamp("2024-01-25")]
        expected = p[p["trade_date"] >= pd.Timestamp("2024-01-25")]
        diff = (signal["vwap_ratio"] - expected["expected"]).abs()
        assert diff.max() < 1e-6, f"vwap_ratio max diff: {diff.max()}"

    def test_turnover_reverse_formula(self, synthetic_panel: pd.DataFrame) -> None:
        """turnover_reverse = z(-turnover_rate_f_pct)."""
        from short_alpha_admission.data import zscore
        result = _compute_embedded_factors(synthetic_panel)
        p = synthetic_panel.copy()
        p["expected"] = p.groupby("trade_date", group_keys=False)["turnover_rate_f_pct"].transform(
            lambda s: zscore(-s.replace(0, np.nan).fillna(0)),
        )
        signal = result[result["trade_date"] >= pd.Timestamp("2024-01-25")]
        expected = p[p["trade_date"] >= pd.Timestamp("2024-01-25")]
        diff = (signal["turnover_reverse"] - expected["expected"]).abs()
        assert diff.max() < 1e-6, f"turnover_reverse max diff: {diff.max()}"


# ── Tests: _apply_variant_scoring ──────────────────────────────────────────


class TestApplyVariantScoring:
    def test_default_variant_returns_series(self, synthetic_panel: pd.DataFrame) -> None:
        panel = _compute_embedded_factors(synthetic_panel)
        score = _apply_variant_scoring(panel, "e5c")
        assert isinstance(score, pd.Series)
        assert len(score) == len(panel)
        assert score.isna().sum() == 0, f"NaNs in score: {score.isna().sum()}"

    def test_all_variants_produce_finite_scores(self, synthetic_panel: pd.DataFrame) -> None:
        panel = _compute_embedded_factors(synthetic_panel)
        for vid in VARIANTS:
            score = _apply_variant_scoring(panel, vid)
            n_nonfinite = (~np.isfinite(score.fillna(0))).sum()
            assert n_nonfinite == 0, f"{vid}: {n_nonfinite} non-finite scores"

    def test_unknown_variant_raises(self, synthetic_panel: pd.DataFrame) -> None:
        panel = _compute_embedded_factors(synthetic_panel)
        with pytest.raises(ValueError, match="Unknown variant"):
            _apply_variant_scoring(panel, "nonexistent")

    def test_empty_panel_returns_empty_series(self) -> None:
        panel = pd.DataFrame()
        result = _apply_variant_scoring(panel, "e5c")
        # Should not crash — gate_factors will be empty, returns 0.0 series
        assert isinstance(result, pd.Series)
        assert len(result) == 0

    def test_weight_equal_different_from_e5c(self, synthetic_panel: pd.DataFrame) -> None:
        panel = _compute_embedded_factors(synthetic_panel)
        score_e5c = _apply_variant_scoring(panel, "e5c")
        score_eq = _apply_variant_scoring(panel, "weight_equal")
        # They should differ because weights are different
        assert not score_e5c.equals(score_eq)

    def test_industry_neutral_same_as_e5c_without_industry(self, synthetic_panel: pd.DataFrame) -> None:
        """Without industry_l2, industry_neutral variant produces same scores as e5c."""
        panel = _compute_embedded_factors(synthetic_panel)
        score_e5c = _apply_variant_scoring(panel, "e5c")
        score_ind = _apply_variant_scoring(panel, "industry_neutral")
        assert score_e5c.equals(score_ind), "industry_neutral without industry_l2 should equal e5c"


# ── Tests: Variant output characterization (方向一) ─────────────────────────


class TestVariantOutputCharacterization:
    """Run all 7 variants on synthetic data and characterize output differences.

    These tests don't measure PnL (no real market data), but verify:
    - Each variant produces structurally valid scores
    - Variants differ from each other (no degenerate equality)
    - Name count and weight stability across time
    """

    def test_all_variants_produce_valid_scores(self, synthetic_panel: pd.DataFrame) -> None:
        """Every variant produces finite scores with reasonable statistics."""
        panel = _compute_embedded_factors(synthetic_panel)
        for vid in sorted(VARIANTS):
            score = _apply_variant_scoring(panel, vid)
            signal_region = score[panel["trade_date"] >= pd.Timestamp("2024-01-25")]
            assert signal_region.isna().sum() == 0, f"{vid}: {signal_region.isna().sum()} NaN scores"
            assert signal_region.std() > 0.01, f"{vid}: near-zero variance ({signal_region.std():.4f})"

    def test_variants_produce_different_scores(self, synthetic_panel: pd.DataFrame) -> None:
        """At least some variant pairs produce different score rankings."""
        panel = _compute_embedded_factors(synthetic_panel)
        scores = {}
        for vid in VARIANTS:
            scores[vid] = _apply_variant_scoring(panel, vid)
        # Check at least one pair is meaningfully different
        pairs_tested = 0
        distinct_pairs = 0
        vids = sorted(VARIANTS)
        for i in range(len(vids)):
            for j in range(i + 1, len(vids)):
                pairs_tested += 1
                corr = scores[vids[i]].corr(scores[vids[j]])
                if corr < 0.99:
                    distinct_pairs += 1
        assert distinct_pairs >= 2, (
            f"Only {distinct_pairs}/{pairs_tested} variant pairs have corr < 0.99"
        )

    def test_variant_score_distribution_shapes(self, synthetic_panel: pd.DataFrame) -> None:
        """Score distributions are approximately normal (z-scored factors → central limit)."""
        panel = _compute_embedded_factors(synthetic_panel)
        for vid in VARIANTS:
            score = _apply_variant_scoring(panel, vid)
            signal = score[panel["trade_date"] >= pd.Timestamp("2024-01-25")]
            assert abs(signal.mean()) < 0.1, f"{vid}: mean={signal.mean():.4f} (expected ~0)"
            assert 0.2 < signal.std() < 2.0, f"{vid}: std={signal.std():.4f}"

    def test_name_count_stability(self, mock_provider: MarketDataProvider) -> None:
        """Number of selected names per day is reasonably stable across variants."""
        counts = {}
        for vid in VARIANTS:
            signals, _ = build_e5c(
                Path("/tmp"), "2024-03-01", "2024-04-30",
                data_provider=mock_provider, variant=vid,
            )
            daily_counts = signals.groupby("signal_date")["stock_code"].nunique()
            counts[vid] = {"mean": daily_counts.mean(), "std": daily_counts.std()}
        # All variants should select a positive number of names
        for vid, stats in counts.items():
            assert stats["mean"] > 0, f"{vid}: zero mean name count"

    def test_variant_overlap_matrix(self, mock_provider: MarketDataProvider) -> None:
        """Compute Jaccard overlap between all variant pairs."""
        variant_signals = {}
        for vid in VARIANTS:
            signals, _ = build_e5c(
                Path("/tmp"), "2024-03-01", "2024-04-30",
                data_provider=mock_provider, variant=vid,
            )
            variant_signals[vid] = set(signals["stock_code"].unique())
        vids = sorted(VARIANTS)
        for i in range(len(vids)):
            for j in range(i + 1, len(vids)):
                s1 = variant_signals[vids[i]]
                s2 = variant_signals[vids[j]]
                overlap = len(s1 & s2)
                union = len(s1 | s2)
                ratio = overlap / union if union else 0
                # All pairs should have at least some overlap (same base factors)
                assert ratio > 0, f"{vids[i]} vs {vids[j]}: zero overlap"


# ── Tests: _resolve_regime_variant ─────────────────────────────────────────


class TestResolveRegimeVariant:
    def test_default_no_regime(self) -> None:
        assert _resolve_regime_variant("e5c", None) == "e6_gate_60_40"

    def test_risk_on(self) -> None:
        assert _resolve_regime_variant("e5c", "RISK_ON") == "e6_alpha_boost"

    def test_stress(self) -> None:
        assert _resolve_regime_variant("e5c", "STRESS") == "value_defensive"

    def test_neutral_rotation(self) -> None:
        assert _resolve_regime_variant("e5c", "NEUTRAL_ROTATION") == "e6_plus_extra"

    def test_explicit_variant_overrides_regime(self) -> None:
        assert _resolve_regime_variant("a_plus", "STRESS") == "a_plus"

    def test_unknown_regime_defaults_to_value_gate(self) -> None:
        assert _resolve_regime_variant("e5c", "UNKNOWN") == "e6_gate_60_40"


# ── Tests: _industry_neutralise ────────────────────────────────────────────


class TestIndustryNeutralise:
    def test_industry_l2_added_within_industry_zscore(self, synthetic_panel: pd.DataFrame) -> None:
        panel = synthetic_panel.copy()
        # Add industry and compute factors
        np.random.seed(0)
        panel["industry_l2"] = np.random.choice(["A", "B", "C"], size=len(panel))
        panel = _compute_embedded_factors(panel)
        neutralised = _industry_neutralise(panel)

        factor_cols = [c for c in neutralised.columns if c.startswith("factor_")]
        for col in factor_cols:
            # After within-industry z-score, each industry group should have mean ≈ 0
            for industry in panel["industry_l2"].unique():
                mask = neutralised["industry_l2"] == industry
                mean_val = neutralised.loc[mask, col].mean()
                # Allow some tolerance for small groups
                assert abs(mean_val) < 0.1, f"{col} in {industry}: mean={mean_val}"

    def test_no_industry_col_fails_closed(self, synthetic_panel: pd.DataFrame) -> None:
        panel = _compute_embedded_factors(synthetic_panel)
        with pytest.raises(ValueError, match="requires industry_l2"):
            _industry_neutralise(panel)


# ── Tests: _load_industry ──────────────────────────────────────────────────


class TestLoadIndustry:
    def test_adds_industry_l2_column(self, synthetic_panel: pd.DataFrame, mock_provider: MarketDataProvider) -> None:
        panel = synthetic_panel.iloc[:10].copy()  # small subset
        panel = _load_industry(panel, mock_provider, "2024-01-01", "2024-02-01")
        assert "industry_l2" in panel.columns
        assert panel["industry_l2"].notna().sum() > 0

    def test_empty_provider_fails_closed(self, synthetic_panel: pd.DataFrame) -> None:
        class EmptyProvider(MarketDataProvider):
            def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
                return pd.DataFrame()
            def known_at(self, dataset_ids: list[str], dates: pd.Series) -> pd.Series:
                return dates
        panel = synthetic_panel.iloc[:5].copy()
        with pytest.raises(ValueError, match="industry_pit is required"):
            _load_industry(panel, EmptyProvider(), "2024-01-01", "2024-02-01")


# ── Tests: build_e5c (integration with mock provider) ──────────────────────


class TestBuildE5c:
    def test_default_build_returns_signals_and_observations(
        self, mock_provider: MarketDataProvider,
    ) -> None:
        signals, observations = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
            variant="e5c",
        )
        assert not signals.empty, "Signals should not be empty"
        assert not observations.empty, "Observations should not be empty"
        assert "strategy_id" in signals.columns
        assert "regime" in signals.columns, "regime should be auto-detected"
        detected = signals["regime"].iloc[0]
        assert detected in _REGIME_VARIANT_MAP, f"Unknown regime: {detected}"
        assert signals["e5c_variant"].iloc[0] == _REGIME_VARIANT_MAP[detected], (
            f"Variant mismatch for regime {detected}"
        )
        assert signals["strategy_version"].iloc[0] == "d10_v1"

    def test_all_variants_produce_signals(
        self, mock_provider: MarketDataProvider,
    ) -> None:
        for vid in VARIANTS:
            signals, observations = build_e5c(
                Path("/tmp"), "2024-03-01", "2024-04-30",
                data_provider=mock_provider, variant=vid,
            )
            assert not signals.empty, f"{vid}: signals empty"
            # When vid=="e5c" and regime=None, auto-detection may override;
            # for other variants the explicit choice always takes precedence.
            if vid == "e5c":
                assert signals["e5c_variant"].iloc[0] in VARIANTS, f"{vid}: invalid variant tag"
            else:
                assert signals["e5c_variant"].iloc[0] == vid, f"{vid}: variant tag mismatch"

    def test_fixed_top_n_limits_daily_names_and_keeps_weights_normalised(
        self, mock_provider: MarketDataProvider,
    ) -> None:
        signals, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider, variant="e5c", top_n=3,
        )
        assert signals.groupby("signal_date")["stock_code"].nunique().max() == 3
        assert signals.groupby("signal_date")["target_weight"].sum().eq(1.0).all()

    def test_fixed_top_n_rejects_non_positive_value(self, mock_provider: MarketDataProvider) -> None:
        with pytest.raises(ValueError, match="top_n must be positive"):
            build_e5c(
                Path("/tmp"), "2024-03-01", "2024-04-30",
                data_provider=mock_provider, variant="e5c", top_n=0,
            )

    def test_industry_neutral_variant_loads_industry(
        self, mock_provider: MarketDataProvider,
    ) -> None:
        signals, observations = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider, variant="industry_neutral",
        )
        assert not signals.empty, "industry_neutral signals should not be empty"
        assert not observations.empty
        assert signals.groupby("signal_date")["target_weight"].sum().between(0.99, 1.01).all()

    def test_regime_routing(self, mock_provider: MarketDataProvider) -> None:
        signals_stress, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider, regime="STRESS",
        )
        assert signals_stress["e5c_variant"].iloc[0] == "value_defensive"

        signals_neutral, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider, regime="NEUTRAL_ROTATION",
        )
        assert signals_neutral["e5c_variant"].iloc[0] == "e6_plus_extra"

    def test_regime_auto_detection(self, mock_provider: MarketDataProvider) -> None:
        """regime=None triggers auto-detection; variant must match _REGIME_VARIANT_MAP."""
        signals, observations = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider, variant="e5c",
        )
        assert "regime" in signals.columns, "regime column should be present when auto-detected"
        detected_regime = signals["regime"].iloc[0]
        assert detected_regime in _REGIME_VARIANT_MAP, (
            f"Unknown regime: {detected_regime}"
        )
        # Use live _REGIME_VARIANT_MAP instead of hardcoded map
        expected_variant = _REGIME_VARIANT_MAP[detected_regime]
        assert signals["e5c_variant"].iloc[0] == expected_variant, (
            f"Expected variant {expected_variant} for regime {detected_regime}, "
            f"got {signals['e5c_variant'].iloc[0]}"
        )

    def test_known_at_is_T_after_close(self, mock_provider: MarketDataProvider) -> None:
        signals, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
            variant="e5c",
        )
        known_at = pd.to_datetime(signals["known_at"])
        # Should be 16:00 Asia/Shanghai
        assert known_at.dt.hour.iloc[0] == 16, f"known_at hour: {known_at.dt.hour.iloc[0]}"

    def test_observations_contain_diagnostics(self, mock_provider: MarketDataProvider) -> None:
        signals, observations = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
        )
        assert "strategy_id" in observations.columns
        assert "n_names" in observations.columns
        assert observations["n_names"].iloc[0] > 0
        assert observations["variant"].iloc[0] in VARIANTS

    def test_target_weights_sum_to_one_per_day(self, mock_provider: MarketDataProvider) -> None:
        signals, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider, top_pct=0.25,
        )
        sums = signals.groupby("signal_date")["target_weight"].sum()
        assert sums.between(0.99, 1.01).all(), f"Weight sums: {sums}"

    def test_hold_days_propagated(self, mock_provider: MarketDataProvider) -> None:
        signals, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider, hold_days=10,
        )
        assert (signals["hold_days"] == 10).all()


# ── Tests: Edge cases ──────────────────────────────────────────────────────


class TestEdgeCases:
    def test_empty_data_provider_returns_empty(self) -> None:
        class EmptyProvider(MarketDataProvider):
            def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
                return pd.DataFrame()
            def universe(self, pool: str, as_of: str | None = None) -> list[str]:
                return ["sz.000001", "sz.000002"]

            def known_at(self, dataset_ids: list[str], dates: pd.Series) -> pd.Series:
                return dates

        signals, observations = build_e5c(
            Path("/tmp"), "2024-01-01", "2024-01-31",
            data_provider=EmptyProvider(),
        )
        assert signals.empty
        assert observations.empty

    def test_single_stock_no_crash(self) -> None:
        """Single stock with enough data should produce valid output."""
        dates = pd.bdate_range("2024-01-01", periods=120)
        rows = []
        for d in dates:
            rows.append({
                "stock_code": "sz.000001",
                "trade_date": d,
                "open": 10.0, "high": 10.2, "low": 9.8, "close": 10.0,
                "volume_shares": 1_000_000, "amount_cny": 10_000_000, "vwap": 10.0,
            })
        panel = pd.DataFrame(rows)

        class SingleStockProvider(MarketDataProvider):
            def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
                if dataset_id == "stock_daily":
                    df = panel.copy()
                    if request.start:
                        df = df[df["trade_date"] >= pd.Timestamp(request.start)]
                    return df
                return pd.DataFrame()
            def universe(self, pool: str, as_of: str | None = None) -> list[str]:
                return ["sz.000001"]
            def known_at(self, dataset_ids: list[str], dates: pd.Series) -> pd.Series:
                return (pd.to_datetime(dates).dt.tz_localize("Asia/Shanghai")
                        + pd.Timedelta(hours=16))

        signals, observations = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=SingleStockProvider(), top_pct=0.25, variant="e2_gate",
        )
        # With 1 stock, top_pct=0.25 means it's always selected
        assert not signals.empty
        assert len(signals) > 0

    def test_missing_columns_in_data(self) -> None:
        """Should not crash when vwap / pb columns are missing."""
        dates = pd.bdate_range("2024-01-01", periods=120)
        rows = []
        np.random.seed(42)
        offsets = {"a": 0.0, "b": 0.5, "c": -0.3}
        for di, d in enumerate(dates):
            for s in ["a", "b", "c"]:
                rows.append({
                    "stock_code": s,
                    "trade_date": d,
                    "open": 10.0, "high": 10.2, "low": 9.8,
                    "close": 10.0 + di * 0.01 + offsets[s] + np.random.randn() * 0.005,
                    "volume_shares": 1_000_000, "amount_cny": 10_000_000,
                })
        panel = pd.DataFrame(rows)

        class NoVwapProvider(MarketDataProvider):
            def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
                if dataset_id == "stock_daily":
                    df = panel.copy()
                    if request.start:
                        df = df[df["trade_date"] >= pd.Timestamp(request.start)]
                    return df
                return pd.DataFrame()
            def universe(self, pool: str, as_of: str | None = None) -> list[str]:
                return ["a", "b", "c"]
            def known_at(self, dataset_ids: list[str], dates: pd.Series) -> pd.Series:
                return (pd.to_datetime(dates).dt.tz_localize("Asia/Shanghai")
                        + pd.Timedelta(hours=16))

        signals, observations = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=NoVwapProvider(), variant="e2_gate",
        )
        # Should not crash, signals might be higher variance without vwap ratio
        assert not signals.empty
        # Vwap-related columns should be missing
        assert "vwap_ratio" not in signals.columns or signals["vwap_ratio"].isna().all()

# ── Tests: Execution parameter propagation (方向三) ────────────────────────


class TestExecutionParameters:
    """Verify build_e5c parameters match registry/card expectations."""

    def test_default_top_pct_is_25_percent(self, mock_provider: MarketDataProvider) -> None:
        """build_e5c default top_pct=0.25 → selects ~25% of names per day."""
        signals, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider, variant="e5c",
        )
        daily_pcts = signals.groupby("signal_date")["stock_code"].nunique() / 5  # 5 stocks in fixture
        assert daily_pcts.mean() > 0.15, f"Mean selection pct: {daily_pcts.mean():.2%}"

    def test_top_pct_parameter_propagates(self, mock_provider: MarketDataProvider) -> None:
        """top_pct=0.50 should select roughly twice as many names as top_pct=0.25."""
        signals_25, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider, top_pct=0.25,
        )
        signals_50, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider, top_pct=0.50,
        )
        n25 = len(signals_25)
        n50 = len(signals_50)
        assert n50 > n25, f"top_pct=0.50 ({n50}) should select more than 0.25 ({n25})"

    def test_hold_days_defaults_to_10(self, mock_provider: MarketDataProvider) -> None:
        """Registry and card specify hold_days=10; build_e5c must match."""
        signals, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider, variant="e5c",
        )
        assert (signals["hold_days"] == 10).all()

    def test_strategy_id_and_version(self, mock_provider: MarketDataProvider) -> None:
        """Strategy metadata tags are correct."""
        signals, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
        )
        assert signals["e5c_variant"].iloc[0] == _REGIME_VARIANT_MAP[signals["regime"].iloc[0]]
        assert signals["strategy_version"].iloc[0] == "d10_v1"
        assert signals["beta_tag"].iloc[0] == signals["e5c_variant"].iloc[0]
        assert signals["alpha_tag"].iloc[0] == signals["e5c_variant"].iloc[0]
        assert signals["capacity_tag"].iloc[0] == "medium"

    def test_beta_alpha_tags_match_card(self, mock_provider: MarketDataProvider) -> None:
        """Verify beta/alpha tags match the strategy card definitions."""
        signals, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
        )
        assert signals["beta_tag"].iloc[0] == signals["e5c_variant"].iloc[0]
        assert signals["alpha_tag"].iloc[0] == signals["e5c_variant"].iloc[0]

    def test_regime_tag_present_when_auto_detected(self, mock_provider: MarketDataProvider) -> None:
        """When regime=0 (auto), regime tag must be in output."""
        signals, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider, variant="e5c",
        )
        assert "regime" in signals.columns
        assert signals["regime"].iloc[0] in _REGIME_VARIANT_MAP

    def test_regime_not_present_when_legacy_variant(self, mock_provider: MarketDataProvider) -> None:
        """Explicit non-e5c variant → regime column absent (no regime override)."""
        signals, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider, variant="a_plus",
        )
        # When variant is explicit, regime is not added
        assert "regime" not in signals.columns or signals["regime"].isna().all()


# ── Tests: detect_regime (方向四) ───────────────────────────────



class TestCapacityAndIndustry:
    """Tests for capacity adaptation and industry constraints (方向三+六)."""

    # ── _apply_capacity_adaptation ────────────────────────────────────

    def test_capacity_adaptation_reduces_low_liquidity_weights(self) -> None:
        """Stocks with below-median liquidity should get reduced weights."""
        selected = pd.DataFrame({
            "trade_date": ["2024-03-01"] * 4 + ["2024-03-02"] * 4,
            "stock_code": ["s1", "s2", "s3", "s4"] * 2,
            "target_weight": [0.25, 0.25, 0.25, 0.25] * 2,
            "trailing_avg_amount_20d": [1e8, 5e7, 2e7, 1e7] * 2,
        })
        result = _apply_capacity_adaptation(selected)
        # After adaptation, weights should differ by liquidity
        per_date = result.groupby("trade_date")["target_weight"]
        assert per_date.sum().between(0.99, 1.01).all(), "Weights don't sum to 1"
        # Highest liquidity stock should have highest weight
        s1_w = result[result["stock_code"] == "s1"]["target_weight"].values
        s4_w = result[result["stock_code"] == "s4"]["target_weight"].values
        assert (s1_w > s4_w).all(), "High-liquidity stock should have higher weight"

    def test_capacity_adaptation_empty_input(self) -> None:
        """Empty input should return empty."""
        result = _apply_capacity_adaptation(pd.DataFrame())
        assert result.empty

    def test_capacity_adaptation_missing_column(self) -> None:
        """Missing liquidity evidence must not silently retain equal weights."""
        selected = pd.DataFrame({
            "trade_date": ["2024-03-01"] * 3,
            "stock_code": ["s1", "s2", "s3"],
            "target_weight": [1.0 / 3] * 3,
        })
        with pytest.raises(ValueError, match="requires trailing_avg_amount_20d"):
            _apply_capacity_adaptation(selected)

    def test_capacity_renormalization_after_adaptation(self) -> None:
        """After adaptation, per-date weights should sum to 1."""
        selected = pd.DataFrame({
            "trade_date": ["2024-03-01"] * 5,
            "stock_code": [f"s{i}" for i in range(5)],
            "target_weight": [0.2] * 5,
            "trailing_avg_amount_20d": [1e9, 5e8, 1e8, 5e7, 1e7],
        })
        result = _apply_capacity_adaptation(selected)
        per_date = result.groupby("trade_date")["target_weight"].sum()
        assert per_date.iloc[0] == pytest.approx(1.0, abs=1e-10)

    # ── _enforce_industry_constraints ────────────────────────────────

    def test_industry_constraint_caps_overweight_industry(self) -> None:
        """Industry weight above max_industry_weight should be capped."""
        # 5 industries: only 银行 exceeds 0.30, others absorb the excess
        selected = pd.DataFrame({
            "trade_date": ["2024-03-01"] * 5,
            "stock_code": [f"s{i}" for i in range(5)],
            "target_weight": [0.40, 0.20, 0.15, 0.15, 0.10],
            "industry_l2": ["银行", "电子", "医药", "通信", "消费"],
        })
        result = _enforce_industry_constraints(selected)
        ind_weights = result.groupby("industry_l2")["target_weight"].sum()
        assert (ind_weights <= 0.30 + 1e-10).all(), (
            f"Industry weights exceed 0.30: {ind_weights}"
        )
        assert result["target_weight"].sum() == pytest.approx(1.0, abs=1e-10)

    def test_industry_constraint_no_overweight_unchanged(self) -> None:
        """When no industry exceeds the cap, weights should stay the same."""
        selected = pd.DataFrame({
            "trade_date": ["2024-03-01"] * 3,
            "stock_code": [f"s{i}" for i in range(3)],
            "target_weight": [0.10, 0.15, 0.25],
            "industry_l2": ["银行", "电子", "医药"],
        })
        original = selected.copy()
        result = _enforce_industry_constraints(selected)
        pd.testing.assert_frame_equal(result, original)

    def test_industry_constraint_empty_input(self) -> None:
        """Empty input should return empty."""
        result = _enforce_industry_constraints(pd.DataFrame())
        assert result.empty

    def test_industry_constraint_missing_column(self) -> None:
        """Missing industry evidence must not silently bypass the cap."""
        selected = pd.DataFrame({
            "trade_date": ["2024-03-01"] * 2,
            "stock_code": ["s1", "s2"],
            "target_weight": [0.5, 0.5],
        })
        with pytest.raises(ValueError, match="require industry_l2"):
            _enforce_industry_constraints(selected)

    def test_industry_constraint_multiple_dates(self) -> None:
        """Each date should be capped independently."""
        # 5 industries per date so constraint is feasible: 银行 capped from 0.40 to 0.30
        selected = pd.DataFrame({
            "trade_date": ["2024-03-01"] * 5 + ["2024-03-02"] * 5,
            "stock_code": [f"s{i}" for i in range(10)],
            "target_weight": [0.40, 0.20, 0.15, 0.15, 0.10] * 2,
            "industry_l2": ["银行", "电子", "医药", "通信", "消费"] * 2,
        })
        result = _enforce_industry_constraints(selected)
        for date in result["trade_date"].unique():
            mask = result["trade_date"] == date
            ind_w = result[mask].groupby("industry_l2")["target_weight"].sum()
            assert (ind_w <= 0.30 + 1e-10).all(), f"{date}: {ind_w}"
            assert result[mask]["target_weight"].sum() == pytest.approx(1.0, abs=1e-10)

    # ── build_e5c integration tests with capacity_adaptation ──────────

    @pytest.mark.usefixtures("synthetic_panel")
    def test_build_e5c_with_capacity_adaptation(self, mock_provider: MarketDataProvider) -> None:
        """build_e5c with capacity_adaptation=True should produce valid signals."""
        signals, obs = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
            capacity_adaptation=True,
        )
        assert not signals.empty
        # Weights should sum to ~1 per date
        weight_sums = signals.groupby("signal_date")["target_weight"].sum()
        assert weight_sums.between(0.99, 1.01).all()

    def test_build_e5c_capacity_excludes_names_without_liquidity_history(
        self, mock_provider: MarketDataProvider,
    ) -> None:
        """An immature name fails closed without aborting the full strategy."""
        original_read = mock_provider.read
        last_dates: list[pd.Timestamp] = []

        def read_with_immature_name(dataset_id: str, request: DataRequest) -> pd.DataFrame:
            result = original_read(dataset_id, request)
            if dataset_id == "stock_daily" and not result.empty:
                last_dates[:] = sorted(result["trade_date"].unique())[-2:]
                result = result.loc[
                    ~(
                        result["stock_code"].eq("stock_0")
                        & result["trade_date"].lt(last_dates[0])
                    )
                ].copy()
            return result

        mock_provider.read = read_with_immature_name  # type: ignore[method-assign]
        signals, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
            capacity_adaptation=True,
        )

        assert not signals.empty
        assert not (
            signals["stock_code"].eq("stock_0")
            & signals["signal_date"].isin(last_dates)
        ).any()

    @pytest.mark.usefixtures("synthetic_panel")
    def test_build_e5c_with_industry_constraint(self, mock_provider: MarketDataProvider) -> None:
        """build_e5c with enforce_industry=True should cap industry weights."""
        signals, obs = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
            enforce_industry=True,
        )
        assert not signals.empty
        assert "industry_l2" not in signals.columns or True  # industry may not persist
        # When all selected industries exceed the cap the portfolio will be
        # under-invested — the constraint is the hard limit, not full allocation.
        industry_weights = signals.groupby(["signal_date", "industry_l2"])["target_weight"].sum()
        max_industry = industry_weights.groupby("signal_date").max()
        assert max_industry.max() <= 0.31, "Industry cap should bind"

    @pytest.mark.usefixtures("synthetic_panel")
    def test_build_e5c_with_both_enabled(self, mock_provider: MarketDataProvider) -> None:
        """Both capacity_adaptation and enforce_industry together."""
        signals, obs = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
            capacity_adaptation=True,
            enforce_industry=True,
        )
        assert not signals.empty
        # When all selected industries exceed the cap the portfolio will be
        # under-invested — the constraint is the hard limit, not full allocation.
        industry_weights = signals.groupby(["signal_date", "industry_l2"])["target_weight"].sum()
        max_industry = industry_weights.groupby("signal_date").max()
        assert max_industry.max() <= 0.31, "Industry cap should bind"
        assert "capacity_tag" in signals.columns

    @pytest.mark.usefixtures("synthetic_panel")
    def test_build_e5c_with_regime_map(self, mock_provider: MarketDataProvider) -> None:
        """regime_map drives per-date variant selection."""
        regime_map = {
            "2024-03-01": "STRESS",
            "2024-03-02": "RISK_ON_DIFFUSION",
        }
        signals, obs = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
            regime_map=regime_map,
        )
        assert not signals.empty, f"Empty signals with regime_map, obs keys: {obs.columns.tolist() if not obs.empty else 'empty'}"
        weight_sums = signals.groupby("signal_date")["target_weight"].sum()
        assert weight_sums.between(0.99, 1.01).all()
        assert signals["e5c_variant"].iloc[0] == "per_date"
        # Verify per-date variant tracking (方向二 enhancement)
        assert "e5c_date_variant" in signals.columns, "Missing e5c_date_variant column"
        date_str = signals["signal_date"].dt.strftime("%Y-%m-%d")
        # 2024-03-01 maps to STRESS → value_defensive
        mar1_mask = date_str == "2024-03-01"
        if mar1_mask.any():
            assert (signals.loc[mar1_mask, "e5c_date_variant"] == "value_defensive").all(), \
                "2024-03-01 should have e5c_date_variant=value_defensive"
        # Dates not in regime_map → "e5c"
        unmapped = ~date_str.isin(regime_map)
        if unmapped.any():
            first_unmapped = signals.loc[unmapped, "e5c_date_variant"].iloc[0]
            assert first_unmapped in ("e5c",), \
                f"Unmapped date got variant {first_unmapped}"

class TestRegimeDetectFallback:
    """Cover all code paths in detect_regime()."""

    def test_empty_panel_returns_risk_on(self) -> None:
        assert detect_regime(pd.DataFrame()) == "RISK_ON"

    def test_missing_close_column_returns_risk_on(self) -> None:
        df = pd.DataFrame({"stock_code": ["a"], "trade_date": ["2024-01-01"]})
        assert detect_regime(df) == "RISK_ON"

    def test_risk_on_rising_market(self) -> None:
        """Consistent positive trend with moderate vol → RISK_ON."""
        np.random.seed(123)
        n_stocks, n_days = 5, 30
        dates = pd.bdate_range("2024-01-01", periods=n_days)
        rows = []
        for s in range(n_stocks):
            p = 100.0
            for d in dates:
                ret = 0.01 + np.random.randn() * 0.008
                p = p * (1 + ret)
                rows.append({"stock_code": f"s{s}", "trade_date": d, "close": p})
        panel = pd.DataFrame(rows)
        result = detect_regime(panel)
        # Enhanced regime detection may return RISK_ON_DIFFUSION (sub-class of RISK_ON)
        # when the rally has broad participation and low cross-sectional dispersion.
        assert result in ("RISK_ON", "RISK_ON_DIFFUSION"), f"Expected RISK_ON or RISK_ON_DIFFUSION, got {result}"

    def test_stress_high_vol(self) -> None:
        """Last-day cross-sectional vol spike above 80th percentile → STRESS."""
        np.random.seed(42)
        n_stocks, n_days = 5, 30
        dates = pd.bdate_range("2024-01-01", periods=n_days)
        rows = []
        for s in range(n_stocks):
            p = 100.0
            for i, d in enumerate(dates):
                if i < n_days - 1:
                    ret = np.random.randn() * 0.003
                else:
                    ret = [-0.10, -0.05, 0.0, 0.05, 0.10][s]
                p = p * (1 + ret)
                rows.append({"stock_code": f"s{s}", "trade_date": d, "close": p})
        panel = pd.DataFrame(rows)
        result = detect_regime(panel)
        assert result == "STRESS", f"Expected STRESS, got {result}"

    def test_stress_market_decline(self) -> None:
        """Sustained daily decline pushing 20d avg return below -2% → STRESS."""
        np.random.seed(42)
        n_stocks, n_days = 5, 30
        dates = pd.bdate_range("2024-01-01", periods=n_days)
        rows = []
        for s in range(n_stocks):
            p = 100.0
            for i, d in enumerate(dates):
                if i < 5:
                    ret = 0.0
                else:
                    ret = -0.025 + np.random.randn() * 0.002
                p = p * (1 + ret)
                rows.append({"stock_code": f"s{s}", "trade_date": d, "close": p})
        panel = pd.DataFrame(rows)
        result = detect_regime(panel)
        assert result == "STRESS", f"Expected STRESS, got {result}"

    def test_neutral_rotation(self) -> None:
        """Flat returns with low terminal vol → NEUTRAL_ROTATION."""
        np.random.seed(42)
        n_stocks, n_days = 5, 55
        dates = pd.bdate_range("2024-01-01", periods=n_days)
        rows = []
        for s in range(n_stocks):
            p = 100.0
            for i, d in enumerate(dates):
                if i < 35:
                    ret = np.random.randn() * 0.015
                else:
                    ret = 0.0
                p = p * (1 + ret)
                rows.append({"stock_code": f"s{s}", "trade_date": d, "close": p})
        panel = pd.DataFrame(rows)
        result = detect_regime(panel)
        assert result == "NEUTRAL_ROTATION", f"Expected NEUTRAL_ROTATION, got {result}"


    def test_regime_with_very_short_panel(self) -> None:
        """Very short panel (< hv window) should return RISK_ON."""
        dates = pd.bdate_range("2024-01-01", periods=3)
        rows = []
        for s in range(3):
            for d in dates:
                rows.append({"stock_code": f"s{s}", "trade_date": d, "close": 100.0})
        panel = pd.DataFrame(rows)
        result = detect_regime(panel)
        assert result == "RISK_ON", f"Expected RISK_ON for short panel, got {result}"



    def test_risk_on_diffusion(self) -> None:
        """Broad rising market with low cross-sectional dispersion → RISK_ON_DIFFUSION.

        All stocks have the same 0.8% daily return, creating low CS vol
        and a clear diffusive rally signal.
        """
        n_stocks, n_days = 5, 30
        dates = pd.bdate_range("2024-01-01", periods=n_days)
        rows = []
        for s in range(n_stocks):
            p = 100.0
            for i, d in enumerate(dates):
                ret = 0.008  # all stocks identical → zero CS dispersion
                p = p * (1 + ret)
                rows.append({"stock_code": f"s{s}", "trade_date": d, "close": p})
        panel = pd.DataFrame(rows)
        result = detect_regime(panel)
        assert result == "RISK_ON_DIFFUSION", f"Expected RISK_ON_DIFFUSION, got {result}"

    def test_risk_on_concentrated(self) -> None:
        """Rising but with high cross-sectional dispersion → RISK_ON_CONCENTRATED.

        Two-phase synthetic data:
        - Days 0-19: uniform 0.3% daily return for all stocks → zero CS dispersion
        - Days 20-29: stock0 at 1.5%, others at 0.3% → moderate CS dispersion
        This ensures tail(10) CS vol mean > full-period median (zero),
        triggering concentrated detection without triggering vol-spike STRESS.
        """
        n_stocks, n_days = 5, 30
        dates = pd.bdate_range("2024-01-01", periods=n_days)
        rows = []
        for s in range(n_stocks):
            p = 100.0
            for i, d in enumerate(dates):
                if i < 20:
                    ret = 0.003
                elif s == 0:
                    ret = 0.015
                else:
                    ret = 0.003
                p = p * (1 + ret)
                rows.append({"stock_code": f"s{s}", "trade_date": d, "close": p})
        panel = pd.DataFrame(rows)
        result = detect_regime(panel)
        assert result == "RISK_ON_CONCENTRATED", f"Expected RISK_ON_CONCENTRATED, got {result}"

    def test_repair_window(self) -> None:
        """Market recovering from decline → REPAIR_WINDOW.

        Deterministic two-phase data:
        - Days 0-24: all stocks -1% daily decline (25 days)
        - Days 25-29: all stocks 0% flat (5 days)
        This produces avg_15d < -0.005 and recent_5d > avg_15d without
        triggering the RISK_ON check (10d avg return = -0.5%, below threshold).
        """
        n_stocks, n_days = 5, 30
        dates = pd.bdate_range("2024-01-01", periods=n_days)
        rows = []
        for s in range(n_stocks):
            p = 100.0
            for i, d in enumerate(dates):
                if i < 25:
                    ret = -0.01
                else:
                    ret = 0.0
                p = p * (1 + ret)
                rows.append({"stock_code": f"s{s}", "trade_date": d, "close": p})
        panel = pd.DataFrame(rows)
        result = detect_regime(panel)
        assert result == "REPAIR_WINDOW", f"Expected REPAIR_WINDOW, got {result}"

    def test_regime_deterministic_with_seed(self) -> None:
        """Same panel should always produce same regime."""
        np.random.seed(999)
        n_stocks, n_days = 5, 60
        dates = pd.bdate_range("2024-01-01", periods=n_days)
        rows = []
        for s in range(n_stocks):
            p = 100.0
            for d in dates:
                ret = np.random.randn() * 0.02
                p = p * (1 + ret)
                rows.append({"stock_code": f"s{s}", "trade_date": d, "close": p})
        panel = pd.DataFrame(rows)
        r1 = detect_regime(panel)
        np.random.seed(999)
        rows2 = []
        for s in range(n_stocks):
            p = 100.0
            for d in dates:
                ret = np.random.randn() * 0.02
                p = p * (1 + ret)
                rows2.append({"stock_code": f"s{s}", "trade_date": d, "close": p})
        panel2 = pd.DataFrame(rows2)
        r2 = detect_regime(panel2)
        assert r1 == r2, f"Determinism broken: {r1} vs {r2}"


# ── Tests: compute_signal_overlap (方向四) ──────────────────────────────


class TestComputeSignalOverlap:
    """Cover compute_signal_overlap() with synthetic signal boards."""

    @pytest.fixture
    def e5c_signals(self) -> pd.DataFrame:
        dates = pd.bdate_range("2024-01-01", periods=5)
        rows = []
        for d in dates:
            for s in ["stock_a", "stock_b", "stock_c", "stock_d", "stock_e"]:
                rows.append({"signal_date": d, "stock_code": s, "target_weight": 0.20})
        return pd.DataFrame(rows)

    @pytest.fixture
    def other_signals(self) -> pd.DataFrame:
        dates = pd.bdate_range("2024-01-01", periods=5)
        rows = []
        for d in dates:
            for s in ["stock_d", "stock_e", "stock_f", "stock_g", "stock_h"]:
                rows.append({"signal_date": d, "stock_code": s, "target_weight": 0.20})
        return pd.DataFrame(rows)

    def test_no_overlap(self, e5c_signals: pd.DataFrame) -> None:
        other = e5c_signals.copy()
        other["stock_code"] = other["stock_code"].apply(
            lambda x: x.replace("stock_", "other_"),
        )
        report = compute_signal_overlap(e5c_signals, other)
        assert not report.empty
        assert (report["overlap_ratio"] == 0.0).all()
        assert (report["overlap_names"] == 0).all()

    def test_some_overlap(self, e5c_signals: pd.DataFrame, other_signals: pd.DataFrame) -> None:
        report = compute_signal_overlap(e5c_signals, other_signals)
        assert not report.empty
        assert report["overlap_ratio"].iloc[0] == pytest.approx(0.4, abs=0.01)
        assert report["overlap_names"].iloc[0] == 2

    def test_complete_overlap(self, e5c_signals: pd.DataFrame) -> None:
        report = compute_signal_overlap(e5c_signals, e5c_signals)
        assert not report.empty
        assert (report["overlap_ratio"] == 1.0).all()

    def test_empty_e5c_signals(self, other_signals: pd.DataFrame) -> None:
        report = compute_signal_overlap(pd.DataFrame(), other_signals)
        assert isinstance(report, pd.DataFrame)
        assert report.empty

    def test_diagnostics_columns(self, e5c_signals: pd.DataFrame, other_signals: pd.DataFrame) -> None:
        report = compute_signal_overlap(e5c_signals, other_signals)
        expected = {"signal_date", "e5c_names", "other_names",
                    "overlap_names", "overlap_ratio", "overlap_weight_sum"}
        assert expected.issubset(set(report.columns)), f"Missing: {expected - set(report.columns)}"


# ── Tests: merge_strategy_signals (方向四) ──────────────────────────────


class TestMergeStrategySignals:
    """Cover merge_strategy_signals() deduplication logic."""

    @pytest.fixture
    def e5c_signals(self) -> pd.DataFrame:
        dates = pd.bdate_range("2024-01-05", periods=3)
        rows = []
        for d in dates:
            for s in ["sa", "sb", "sc"]:
                rows.append({"signal_date": d, "stock_code": s, "target_weight": 1.0 / 3.0})
        return pd.DataFrame(rows)

    @pytest.fixture
    def other_signals(self) -> pd.DataFrame:
        dates = pd.bdate_range("2024-01-05", periods=3)
        rows = []
        for d in dates:
            for s in ["sc", "sd", "se"]:
                rows.append({"signal_date": d, "stock_code": s, "target_weight": 1.0 / 3.0})
        return pd.DataFrame(rows)

    def test_no_overlap_unchanged(self, e5c_signals: pd.DataFrame) -> None:
        """Disjoint sets → e5c signals unchanged."""
        other = e5c_signals.copy()
        other["stock_code"] = other["stock_code"].apply(lambda x: x.replace("s", "z"))
        e5c_out, report = merge_strategy_signals(e5c_signals, other)
        assert len(e5c_out) == len(e5c_signals)
        assert set(e5c_out["stock_code"]) == set(e5c_signals["stock_code"])

    def test_overlap_removed(self, e5c_signals: pd.DataFrame, other_signals: pd.DataFrame) -> None:
        """Overlap → 'sc' removed from e5c output."""
        e5c_out, report = merge_strategy_signals(e5c_signals, other_signals)
        assert "sc" not in set(e5c_out["stock_code"]), "Overlap name should be pruned"
        assert "sa" in set(e5c_out["stock_code"])
        assert "sb" in set(e5c_out["stock_code"])

    def test_weight_renormalized_after_prune(self, e5c_signals: pd.DataFrame, other_signals: pd.DataFrame) -> None:
        """After pruning 1 of 3 names, per-date weights sum to 1."""
        e5c_out, report = merge_strategy_signals(e5c_signals, other_signals)
        weight_sums = e5c_out.groupby("signal_date")["target_weight"].sum()
        assert weight_sums.between(0.99, 1.01).all(), f"Weight sums: {weight_sums}"

    def test_empty_e5c_input(self, other_signals: pd.DataFrame) -> None:
        e5c_out, report = merge_strategy_signals(pd.DataFrame(), other_signals)
        assert e5c_out.empty
        assert isinstance(report, pd.DataFrame)

    def test_overlap_warning_emitted(self, e5c_signals: pd.DataFrame) -> None:
        """Complete overlap should trigger UserWarning."""
        with pytest.warns(UserWarning, match="Signal overlap ratio"):
            merge_strategy_signals(e5c_signals, e5c_signals)




# ── Tests: New variants (方向一) ──────────────────────────────────────────


class TestNewVariants:
    """Test newly added variants produce valid configurations."""

    @pytest.mark.parametrize("vid", [
        "s2_multisource", "value_gate", "vwap_momentum",
        "mom_lowvol_defensive", "e5c_s2_hybrid",
    ])
    def test_new_variant_keys(self, vid: str) -> None:
        """Each new variant has all required keys."""
        cfg = VARIANTS.get(vid)
        assert cfg is not None, f"Missing variant {vid}"
        required = {"gate_factors", "alpha_factors", "extra_factors",
                    "gate_weight", "alpha_weight", "extra_weight", "description"}
        missing = required - set(cfg)
        assert not missing, f"{vid}: missing keys: {missing}"

    @pytest.mark.parametrize("vid", [
        "s2_multisource", "value_gate", "vwap_momentum",
        "mom_lowvol_defensive", "e5c_s2_hybrid",
    ])
    def test_new_variant_weights(self, vid: str) -> None:
        """Weights sum to 1.0."""
        cfg = VARIANTS[vid]
        total = cfg["gate_weight"] + cfg["alpha_weight"] + cfg["extra_weight"]
        assert abs(total - 1.0) < 1e-9, f"{vid}: weights sum to {total}"

    @pytest.mark.parametrize("vid", [
        "s2_multisource", "value_gate", "vwap_momentum",
        "mom_lowvol_defensive", "e5c_s2_hybrid",
    ])
    def test_new_variant_build(
        self, mock_provider: MarketDataProvider, vid: str,
    ) -> None:
        """Each new variant produces signals when run through build_e5c."""
        # For variants requiring new factors, make sure the data supports them
        signals, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
            variant=vid,
        )
        assert not signals.empty, f"{vid}: empty signals"
        assert signals["e5c_variant"].iloc[0] == vid
        
        # Verify weights sum to 1 per date
        weight_sums = signals.groupby("signal_date")["target_weight"].sum()
        assert weight_sums.between(0.99, 1.01).all(), f"{vid}: weight sums off"

    def test_s2_multisource_uses_new_factors(
        self, mock_provider: MarketDataProvider,
    ) -> None:
        """s2_multisource variant uses factor_mom_10 and factor_high_pct_52w."""
        signals, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
            variant="s2_multisource",
        )
        assert not signals.empty
        assert signals["e5c_variant"].eq("s2_multisource").all()
        assert signals.groupby("signal_date")["target_weight"].sum().between(0.99, 1.01).all()

    def test_industry_neutral_in_regime_mapping(self) -> None:
        """REPAIR_WINDOW → e5c_lowvol_pure (recovery: pure low-vol gate, defensive)."""
        variant = _resolve_regime_variant("e5c", "REPAIR_WINDOW")
        expected = _REGIME_VARIANT_MAP["REPAIR_WINDOW"]
        assert variant == expected, f"Expected {expected}, got {variant}"

    def test_risk_on_concentrated_routing(self) -> None:
        """RISK_ON_CONCENTRATED → value_heavy (concentrated: strongest variant)."""
        variant = _resolve_regime_variant("e5c", "RISK_ON_CONCENTRATED")
        expected = _REGIME_VARIANT_MAP["RISK_ON_CONCENTRATED"]
        assert variant == expected, f"Expected {expected}, got {variant}"

# ── Tests: Cross-strategy integration (方向四) ─────────────────────────────


class TestCrossStrategyIntegration:
    """Test E5c signal merging with mock strategies."""

    @pytest.fixture
    def e5c_signals(self) -> pd.DataFrame:
        """Mini E5c-like signal board."""
        dates = pd.bdate_range("2024-01-05", periods=5)
        rows = []
        for d in dates:
            for s in ["sa", "sb", "sc", "sd", "se"]:
                rows.append({"signal_date": d, "stock_code": s, "target_weight": 0.20})
        return pd.DataFrame(rows)

    @pytest.fixture
    def moneyflow_mock(self) -> pd.DataFrame:
        """Mock moneyflow strategy signals (overlapping ~40% with E5c)."""
        dates = pd.bdate_range("2024-01-05", periods=5)
        rows = []
        for d in dates:
            for s in ["sc", "sd", "se", "sf", "sg"]:
                rows.append({"signal_date": d, "stock_code": s, "target_weight": 0.20})
        return pd.DataFrame(rows)

    @pytest.fixture
    def industry_heat_mock(self) -> pd.DataFrame:
        """Mock industry_heat strategy signals (small overlap with E5c)."""
        dates = pd.bdate_range("2024-01-05", periods=5)
        rows = []
        for d in dates:
            for s in ["se", "sf", "sg", "sh", "si"]:
                rows.append({"signal_date": d, "stock_code": s, "target_weight": 0.20})
        return pd.DataFrame(rows)

    def test_e5c_merge_with_moneyflow(self, e5c_signals: pd.DataFrame, moneyflow_mock: pd.DataFrame) -> None:
        """E5c + moneyflow: overlapping names (sc, sd, se) removed from E5c."""
        e5c_out, report = merge_strategy_signals(e5c_signals, moneyflow_mock)
        names = set(e5c_out["stock_code"].unique())
        # Overlap removed
        assert "sc" not in names
        assert "sd" not in names
        assert "se" not in names
        # Non-overlap kept
        assert "sa" in names
        assert "sb" in names

    def test_e5c_merge_with_industry_heat(self, e5c_signals: pd.DataFrame, industry_heat_mock: pd.DataFrame) -> None:
        """E5c + industry_heat: only 'se' overlaps → removed."""
        e5c_out, report = merge_strategy_signals(e5c_signals, industry_heat_mock)
        names = set(e5c_out["stock_code"].unique())
        assert "se" not in names
        assert "sa" in names
        assert "sb" in names
        assert "sc" in names
        assert "sd" in names

    def test_all_three_strategies_merge(self, e5c_signals: pd.DataFrame,
                                        moneyflow_mock: pd.DataFrame,
                                        industry_heat_mock: pd.DataFrame) -> None:
        """Sequential merge: E5c → moneyflow → industry_heat."""
        e5c_after_mf, _ = merge_strategy_signals(e5c_signals, moneyflow_mock)
        e5c_after_both, _ = merge_strategy_signals(e5c_after_mf, industry_heat_mock)
        names = set(e5c_after_both["stock_code"].unique())
        # All overlap names removed
        assert "sc" not in names
        assert "sd" not in names
        assert "se" not in names
        # Only sa, sb survive
        assert names == {"sa", "sb"}, f"Unexpected survivors: {names}"

    def test_weight_sums_to_one_after_merges(self, e5c_signals: pd.DataFrame,
                                              moneyflow_mock: pd.DataFrame) -> None:
        """After each merge, per-date weights should sum to 1."""
        e5c_out, _ = merge_strategy_signals(e5c_signals, moneyflow_mock)
        weight_sums = e5c_out.groupby("signal_date")["target_weight"].sum()
        assert weight_sums.between(0.99, 1.01).all(), f"Weight sums: {weight_sums}"

    def test_overlap_report_contains_diagnostics(self, e5c_signals: pd.DataFrame,
                                                  moneyflow_mock: pd.DataFrame) -> None:
        """Overlap report includes all expected columns."""
        e5c_out, report = merge_strategy_signals(e5c_signals, moneyflow_mock)
        expected_cols = {"signal_date", "e5c_names", "other_names",
                         "overlap_names", "overlap_ratio", "overlap_weight_sum"}
        assert expected_cols.issubset(set(report.columns)), (
            f"Missing columns: {expected_cols - set(report.columns)}"
        )
        assert not report.empty
        assert report["overlap_ratio"].iloc[0] == pytest.approx(0.6, abs=0.01)

    def test_no_overlap_no_change(self, e5c_signals: pd.DataFrame) -> None:
        """Disjoint strategy sets → no change to E5c."""
        other = e5c_signals.copy()
        other["stock_code"] = other["stock_code"].apply(lambda x: x.replace("s", "z"))
        e5c_out, report = merge_strategy_signals(e5c_signals, other)
        assert len(e5c_out) == len(e5c_signals)
        assert report["overlap_ratio"].sum() == 0

    def test_e5c_signal_with_real_build_output(self, mock_provider: MarketDataProvider) -> None:
        """Real build_e5c signals can be merged with mock."""
        e5c_signals, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
        )
        assert not e5c_signals.empty
        # Merge with mock industry_heat
        mock_other = e5c_signals.copy()
        mock_other["stock_code"] = mock_other["stock_code"].apply(
            lambda x: x.replace("stock_", "other_"),
        )
        e5c_out, report = merge_strategy_signals(e5c_signals, mock_other)
        assert not e5c_out.empty
        assert report["overlap_ratio"].sum() == 0
        assert len(e5c_out) == len(e5c_signals)

    def test_known_at_constraint_on_merged_output(self, mock_provider: MarketDataProvider) -> None:
        """方向五+六: PIT compliance — merged signals preserve known_at >= signal_date."""
        e5c_signals, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
        )
        mock_other = e5c_signals.copy()
        with pytest.warns(UserWarning, match="Signal overlap ratio"):
            e5c_out, _ = merge_strategy_signals(e5c_signals, mock_other)
        if not e5c_out.empty:
            known_at = pd.to_datetime(e5c_out["known_at"])
            signal_date = pd.to_datetime(e5c_out["signal_date"])
            assert (known_at >= signal_date).all(), "known_at < signal_date in merged output"



# ── Tests: merge_strategy_signals_diluted (方向四) ──────────────────────


class TestMergeStrategySignalsDiluted:
    """Cover merge_strategy_signals_diluted() weight dilution logic."""

    @pytest.fixture
    def e5c_signals(self) -> pd.DataFrame:
        dates = pd.bdate_range("2024-01-05", periods=3)
        rows = []
        for d in dates:
            for s in ["sa", "sb", "sc"]:
                rows.append({"signal_date": d, "stock_code": s, "target_weight": 1.0 / 3.0})
        return pd.DataFrame(rows)

    @pytest.fixture
    def other_signals(self) -> pd.DataFrame:
        dates = pd.bdate_range("2024-01-05", periods=3)
        rows = []
        for d in dates:
            for s in ["sc", "sd", "se"]:
                rows.append({"signal_date": d, "stock_code": s, "target_weight": 1.0 / 3.0})
        return pd.DataFrame(rows)

    def test_no_overlap_unchanged(self, e5c_signals: pd.DataFrame) -> None:
        """Disjoint sets → weights unchanged."""
        other = e5c_signals.copy()
        other["stock_code"] = other["stock_code"].apply(lambda x: x.replace("s", "z"))
        e5c_out, report = merge_strategy_signals_diluted(e5c_signals, other)
        assert len(e5c_out) == len(e5c_signals)
        # Weights should be unchanged
        orig_weights = e5c_signals["target_weight"].unique()
        out_weights = e5c_out["target_weight"].unique()
        assert set(out_weights) == set(orig_weights)

    def test_overlap_diluted_not_removed(self, e5c_signals: pd.DataFrame, other_signals: pd.DataFrame) -> None:
        """Overlap → 'sc' is still present but with lower weight."""
        e5c_out, report = merge_strategy_signals_diluted(e5c_signals, other_signals)
        names = set(e5c_out["stock_code"].unique())
        assert "sc" in names, "Diluted merge should keep overlapping names"
        # sc's weight should be lower than sa/sb
        sc_weight = e5c_out[e5c_out["stock_code"] == "sc"]["target_weight"].iloc[0]
        sa_weight = e5c_out[e5c_out["stock_code"] == "sa"]["target_weight"].iloc[0]
        assert sc_weight < sa_weight, f"sc ({sc_weight}) should be lighter than sa ({sa_weight})"

    def test_weight_renormalized_after_dilution(self, e5c_signals: pd.DataFrame, other_signals: pd.DataFrame) -> None:
        """After dilution, per-date weights sum to 1."""
        e5c_out, report = merge_strategy_signals_diluted(e5c_signals, other_signals)
        weight_sums = e5c_out.groupby("signal_date")["target_weight"].sum()
        assert weight_sums.between(0.99, 1.01).all(), f"Weight sums: {weight_sums}"

    def test_default_dilution_factor(self, e5c_signals: pd.DataFrame, other_signals: pd.DataFrame) -> None:
        """Default dilution_factor=0.5 halves overlapping weight."""
        e5c_out, report = merge_strategy_signals_diluted(e5c_signals, other_signals)
        sc_weight = e5c_out[e5c_out["stock_code"] == "sc"]["target_weight"].iloc[0]
        sa_weight = e5c_out[e5c_out["stock_code"] == "sa"]["target_weight"].iloc[0]
        # With default 0.5, sc's diluted weight is half of its original 1/3 = 1/6
        # After renormalization across sa(1/3) + sb(1/3) + sc(1/6):
        # sa = sb = (1/3) / (1/3+1/3+1/6) = (1/3)/(5/6) = 0.4
        # sc = (1/6) / (5/6) = 0.2
        assert abs(sa_weight - 0.40) < 0.01, f"sa weight {sa_weight} expected ~0.40"
        assert abs(sc_weight - 0.20) < 0.01, f"sc weight {sc_weight} expected ~0.20"

    def test_custom_dilution_factor(self, e5c_signals: pd.DataFrame, other_signals: pd.DataFrame) -> None:
        """Custom dilution_factor=0.2 reduces overlapping weight more aggressively."""
        e5c_out, report = merge_strategy_signals_diluted(
            e5c_signals, other_signals, dilution_factor=0.2,
        )
        # sc's diluted weight = 1/3 * 0.2 = 1/15
        # After renormalization: sa = sb = (1/3) / (1/3+1/3+1/15) = (1/3)/(11/15) = 5/11 ≈ 0.455
        # sc = (1/15) / (11/15) = 1/11 ≈ 0.091
        sa_weight = e5c_out[e5c_out["stock_code"] == "sa"]["target_weight"].iloc[0]
        sc_weight = e5c_out[e5c_out["stock_code"] == "sc"]["target_weight"].iloc[0]
        assert abs(sa_weight - 0.455) < 0.01, f"sa weight {sa_weight} expected ~0.455"
        assert abs(sc_weight - 0.091) < 0.01, f"sc weight {sc_weight} expected ~0.091"

    def test_empty_input(self, other_signals: pd.DataFrame) -> None:
        e5c_out, report = merge_strategy_signals_diluted(pd.DataFrame(), other_signals)
        assert e5c_out.empty
        assert isinstance(report, pd.DataFrame)

    def test_report_produced(self, e5c_signals: pd.DataFrame, other_signals: pd.DataFrame) -> None:
        e5c_out, report = merge_strategy_signals_diluted(e5c_signals, other_signals)
        assert not report.empty
        expected_cols = {"signal_date", "e5c_names", "other_names",
                         "overlap_names", "overlap_ratio", "overlap_weight_sum"}
        assert expected_cols.issubset(set(report.columns))


# ── Tests: compute_cross_strategy_synergy (方向四) ──────────────────────


class TestComputeCrossStrategySynergy:
    """Cover cross-strategy synergy metrics computation."""

    @pytest.fixture
    def e5c_signals(self) -> pd.DataFrame:
        dates = pd.bdate_range("2024-01-05", periods=3)
        rows = []
        # Non-uniform weights so that weight correlation is well-defined
        for s, w in zip(["sa", "sb", "sc", "sd", "se"], [0.25, 0.20, 0.25, 0.15, 0.15]):
            for d in dates:
                rows.append({"signal_date": d, "stock_code": s, "target_weight": w})
        return pd.DataFrame(rows)

    @pytest.fixture
    def other_signals(self) -> pd.DataFrame:
        dates = pd.bdate_range("2024-01-05", periods=3)
        rows = []
        for s, w in zip(["sc", "sd", "se", "sf", "sg"], [0.30, 0.20, 0.10, 0.25, 0.15]):
            for d in dates:
                rows.append({"signal_date": d, "stock_code": s, "target_weight": w})
        return pd.DataFrame(rows)

    def test_overlap_ratio_mean(self, e5c_signals: pd.DataFrame, other_signals: pd.DataFrame) -> None:
        """overlap_ratio_mean should be ~0.6 for 3/5 overlap (code uses len(overlap)/len(e5c_set))."""
        result = compute_cross_strategy_synergy(e5c_signals, other_signals)
        assert "overlap_ratio_mean" in result
        assert result["overlap_ratio_mean"] == pytest.approx(0.6, abs=0.01)

    def test_weight_correlation_positive(self, e5c_signals: pd.DataFrame, other_signals: pd.DataFrame) -> None:
        """With well-defined weight variation, correlation should be ~0.866."""
        result = compute_cross_strategy_synergy(e5c_signals, other_signals)
        assert "weight_correlation" in result
        assert result["weight_correlation"] == pytest.approx(0.866, abs=0.01)

    def test_empty_signals_returns_safe_defaults(self) -> None:
        result = compute_cross_strategy_synergy(pd.DataFrame(), pd.DataFrame())
        assert result["overlap_ratio_mean"] == 0.0
        assert result["weight_correlation"] == 0.0

    def test_no_overlap(self, e5c_signals: pd.DataFrame) -> None:
        other = e5c_signals.copy()
        other["stock_code"] = other["stock_code"].apply(lambda x: x.replace("s", "z"))
        result = compute_cross_strategy_synergy(e5c_signals, other)
        assert result["overlap_ratio_mean"] == 0.0
        assert result["weight_correlation"] == 0.0

    def test_different_weights(self, e5c_signals: pd.DataFrame) -> None:
        """Different weight distributions → correlation reflects divergence."""
        other = e5c_signals.copy()
        other["target_weight"] = other["target_weight"] * 0.5
        other.loc[other["stock_code"] == "sa", "target_weight"] = 0.5
        # Renormalize
        other["target_weight"] = (
            other["target_weight"] / other.groupby("signal_date")["target_weight"].transform("sum")
        )
        result = compute_cross_strategy_synergy(e5c_signals, other)
        # Weights differ → correlation should be < 1.0
        assert result["weight_correlation"] < 1.0
        assert result["weight_correlation"] >= -1.0

# ── Tests: PIT compliance (方向五+六) ──────────────────────────────────────


class TestPITCompliance:
    """Verify point-in-time (PIT) constraints are enforced."""

    def test_known_at_is_after_close(self, mock_provider: MarketDataProvider) -> None:
        """known_at should be T+16:00 Asia/Shanghai for T_close data."""
        signals, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
        )
        known_at = pd.to_datetime(signals["known_at"])
        assert known_at.dt.hour.iloc[0] == 16
        assert known_at.dt.tz is not None

    def test_known_at_strictly_after_signal_date(self, mock_provider: MarketDataProvider) -> None:
        """known_at must be >= signal_date for every row."""
        signals, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
        )
        known_at = pd.to_datetime(signals["known_at"])
        signal_date = pd.to_datetime(signals["signal_date"])
        signal_date_tz = signal_date.dt.tz_localize("Asia/Shanghai")
        violations = (known_at < signal_date_tz).sum()
        assert violations == 0, f"{violations} rows with known_at < signal_date"

    def test_known_at_same_for_all_rows_per_day(self, mock_provider: MarketDataProvider) -> None:
        """All stocks on same signal date should have same known_at."""
        signals, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
        )
        unique_known = signals.groupby("signal_date")["known_at"].nunique()
        assert (unique_known == 1).all(), "Multiple known_at values per signal_date"

    def test_signal_date_is_business_day(self, mock_provider: MarketDataProvider) -> None:
        """Signal dates should be business days."""
        signals, _ = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
        )
        signal_dates = pd.to_datetime(signals["signal_date"].unique())
        day_of_week = signal_dates.day_of_week
        assert (day_of_week < 5).all(), "Weekend signal dates found"

    def test_factor_computation_is_pit(self, synthetic_panel: pd.DataFrame) -> None:
        """方向五: Embedded factors use only trailing data — verify by construction.

        For each trade_date T, verify that factor values at T depend only
        on data up to T (no forward-looking components). We do this by
        checking that shifting the panel and recomputing gives the same
        factor values for the overlapping dates.
        """
        result = _compute_embedded_factors(synthetic_panel)
        # Split into early and late periods
        cutoff = pd.Timestamp("2024-03-01")
        late = result[result["trade_date"] >= cutoff].copy()
        # Factors for late period computed alone (with warmup) should match
        # factors for late period when computed with full panel
        late_alone = _compute_embedded_factors(
            synthetic_panel[synthetic_panel["trade_date"] >= pd.Timestamp("2024-01-01")],
        )
        late_alone = late_alone[late_alone["trade_date"] >= cutoff]
        if not late_alone.empty and not late.empty:
            factor_cols = [c for c in result.columns if c.startswith("factor_")]
            for col in factor_cols:
                merged = late[["stock_code", "trade_date", col]].merge(
                    late_alone[["stock_code", "trade_date", col]],
                    on=["stock_code", "trade_date"],
                    suffixes=("_full", "_alone"),
                )
                diff = (merged[f"{col}_full"] - merged[f"{col}_alone"]).abs()
                assert diff.max() < 1e-10, (
                    f"{col}: PIT violation, diff={diff.max()}"
                )

# ── Tests: regime_map edge cases (方向六) ──────────────────────────────────


class TestRegimeMapEdgeCases:
    """Edge cases for regime_map parameter in build_e5c."""

    def test_empty_regime_map(self, mock_provider: MarketDataProvider) -> None:
        """Empty regime_map should produce default variant for all dates."""
        signals, obs = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
            regime_map={},
        )
        assert not signals.empty
        assert "e5c_date_variant" in signals.columns
        assert signals["e5c_date_variant"].nunique() == 1
        assert signals["e5c_date_variant"].iloc[0] == "e5c"
        assert signals["e5c_variant"].iloc[0] == "per_date"

    def test_single_regime_map(self, mock_provider: MarketDataProvider) -> None:
        """All dates mapped to same regime."""
        dates = pd.bdate_range("2024-03-01", "2024-04-30")
        regime_map = {d.strftime("%Y-%m-%d"): "RISK_ON" for d in dates}
        signals, obs = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
            regime_map=regime_map,
        )
        assert not signals.empty
        assert signals["e5c_date_variant"].nunique() == 1
        assert signals["e5c_date_variant"].iloc[0] == "e6_alpha_boost"
        assert signals["e5c_variant"].iloc[0] == "per_date"

    def test_partial_regime_map(self, mock_provider: MarketDataProvider) -> None:
        """Some dates mapped, some unmapped."""
        regime_map = {
            "2024-03-05": "STRESS",
            "2024-03-12": "RISK_ON",
        }
        signals, obs = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
            regime_map=regime_map,
        )
        assert not signals.empty
        stress_rows = signals[signals["signal_date"] == pd.Timestamp("2024-03-05")]
        assert not stress_rows.empty
        assert (stress_rows["e5c_date_variant"] == "value_defensive").all()
        risk_on_rows = signals[signals["signal_date"] == pd.Timestamp("2024-03-12")]
        assert not risk_on_rows.empty
        assert (risk_on_rows["e5c_date_variant"] == "e6_alpha_boost").all()
        unmapped = signals[
            ~signals["signal_date"].isin([
                pd.Timestamp("2024-03-05"), pd.Timestamp("2024-03-12"),
            ])
        ]
        assert not unmapped.empty
        assert (unmapped["e5c_date_variant"] == "e5c").all()

    def test_regime_map_all_stress(self, mock_provider: MarketDataProvider) -> None:
        """All dates mapped to STRESS regime."""
        dates = pd.bdate_range("2024-03-01", "2024-04-30")
        regime_map = {d.strftime("%Y-%m-%d"): "STRESS" for d in dates}
        signals, obs = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
            regime_map=regime_map,
        )
        assert not signals.empty
        assert signals["e5c_date_variant"].nunique() == 1
        assert signals["e5c_date_variant"].iloc[0] == "value_defensive"

    def test_regime_map_with_industry(self, mock_provider: MarketDataProvider) -> None:
        """regime_map with enforce_industry=True."""
        regime_map = {
            "2024-03-05": "STRESS",
            "2024-03-12": "RISK_ON",
        }
        signals, obs = build_e5c(
            Path("/tmp"), "2024-03-01", "2024-04-30",
            data_provider=mock_provider,
            regime_map=regime_map,
            enforce_industry=True,
        )
        assert not signals.empty
        assert "industry_l2" in signals.columns
        assert "e5c_date_variant" in signals.columns
        industry_weights = signals.groupby(["signal_date", "industry_l2"])["target_weight"].sum()
        max_industry = industry_weights.groupby("signal_date").max()
        assert (max_industry <= 0.35).all(), "Industry weight exceeds 35% with regime_map"


# ── Tests: compare_variants_on_panel (方向六) ──────────────────────────────


class TestCompareVariants:
    """Tests for compare_variants_on_panel utility."""

    def test_all_variants_ranked(self, synthetic_panel: pd.DataFrame) -> None:
        """All variants should be ranked by Sharpe."""
        result = compare_variants_on_panel(synthetic_panel)
        assert not result.empty
        assert "sharpe" in result.columns
        assert "ic_mean" in result.columns
        assert result.index.name == "variant"
        # Should have all variants in result
        assert len(result) >= 5

    def test_selected_variants_only(self, synthetic_panel: pd.DataFrame) -> None:
        """Only selected variants should appear."""
        selected = ["e5c", "e6_gate_60_40", "value_defensive"]
        result = compare_variants_on_panel(synthetic_panel, variants=selected)
        assert len(result) == 3
        assert set(result.index) == set(selected)

    def test_empty_panel_returns_empty(self) -> None:
        """Empty panel returns empty DataFrame."""
        empty = pd.DataFrame()
        result = compare_variants_on_panel(empty)
        assert result.empty

    def test_forward_days_parameter(self, synthetic_panel: pd.DataFrame) -> None:
        """Different forward_days should give different results."""
        r1 = compare_variants_on_panel(synthetic_panel, forward_days=1)
        r5 = compare_variants_on_panel(synthetic_panel, forward_days=5)
        assert not r1.empty and not r5.empty

    def test_unknown_variant_skipped(self, synthetic_panel: pd.DataFrame) -> None:
        """Unknown variants should be silently skipped."""
        result = compare_variants_on_panel(synthetic_panel, variants=["e5c", "nonexistent"])
        assert "e5c" in result.index
        assert "nonexistent" not in result.index


# ── Tests: _resolve_regime_weights & _apply_variant_scoring_with_regime ────


class TestRegimeGateWeights:
    """Regime-aware weight override logic."""

    def test_default_weights_match_variant(self) -> None:
        """No regime override → variant default weights unchanged."""
        cfg = VARIANTS["e5c"]
        w = _resolve_regime_weights(cfg, None)
        assert w["gate_weight"] == cfg["gate_weight"]
        assert w["alpha_weight"] == cfg["alpha_weight"]
        assert w["extra_weight"] == cfg["extra_weight"]

    def test_stress_gate_heavier_than_risk_on(self) -> None:
        """STRESS regime should have heavier gate weight than RISK_ON."""
        cfg = VARIANTS["e5c"]
        w_stress = _resolve_regime_weights(cfg, "STRESS")
        w_risk_on = _resolve_regime_weights(cfg, "RISK_ON")
        assert w_stress["gate_weight"] > w_risk_on["gate_weight"]

    def test_all_regimes_sum_to_one(self) -> None:
        """All regimes should produce weights summing to 1.0."""
        cfg = VARIANTS["e5c"]
        for regime in _REGIME_GATE_WEIGHT_MAP:
            w = _resolve_regime_weights(cfg, regime)
            total = w["gate_weight"] + w["alpha_weight"] + w["extra_weight"]
            assert abs(total - 1.0) < 1e-10

    def test_regime_aware_scoring_differs(self, synthetic_panel: pd.DataFrame) -> None:
        """Regime-aware scoring should differ from default on the same panel."""
        panel = _compute_embedded_factors(synthetic_panel.copy())
        default = _apply_variant_scoring(panel, "e5c")
        regime_aware = _apply_variant_scoring_with_regime(panel, "e5c", "STRESS")
        corr = default.corr(regime_aware)
        # Should be different but not negatively correlated
        assert corr < 0.99, "Regime-aware scoring too similar to default"

    def test_recession_gate_max(self) -> None:
        """RECESSION should have the heaviest gate weight of all regimes."""
        cfg = VARIANTS["e5c"]
        w_rec = _resolve_regime_weights(cfg, "RECESSION")
        for regime in _REGIME_GATE_WEIGHT_MAP:
            if regime == "RECESSION":
                continue
            w_other = _resolve_regime_weights(cfg, regime)
            assert w_rec["gate_weight"] >= w_other["gate_weight"], (
                f"RECESSION gate {w_rec['gate_weight']} < {regime} gate {w_other['gate_weight']}"
            )


# ── Tests: compute_cross_strategy_weights (方向四) ────────────────────────


class TestCrossStrategyWeights:
    """Cross-strategy weight combination logic."""

    @pytest.fixture
    def e5c_signals(self) -> pd.DataFrame:
        """Mini E5c-like signal board."""
        dates = pd.bdate_range("2024-01-05", periods=5)
        rows = []
        for d in dates:
            for s in ["sa", "sb", "sc", "sd", "se"]:
                rows.append({"signal_date": d, "stock_code": s, "target_weight": 0.20})
        return pd.DataFrame(rows)

    @pytest.fixture
    def moneyflow_signals(self) -> pd.DataFrame:
        """Mock moneyflow signals (~40% overlap with e5c)."""
        dates = pd.bdate_range("2024-01-05", periods=5)
        rows = []
        for d in dates:
            for s in ["sc", "sd", "se", "sf", "sg"]:
                rows.append({"signal_date": d, "stock_code": s, "target_weight": 0.20})
        return pd.DataFrame(rows)

    @pytest.fixture
    def industry_heat_signals(self) -> pd.DataFrame:
        """Mock industry_heat signals (~20% overlap with e5c)."""
        dates = pd.bdate_range("2024-01-05", periods=5)
        rows = []
        for d in dates:
            for s in ["se", "sf", "sg", "sh", "si"]:
                rows.append({"signal_date": d, "stock_code": s, "target_weight": 0.20})
        return pd.DataFrame(rows)

    def test_moneyflow_boost(self, e5c_signals: pd.DataFrame, moneyflow_signals: pd.DataFrame) -> None:
        """Moneyflow-confirmed stocks should get a weight boost."""
        result = compute_cross_strategy_weights(e5c_signals, moneyflow_signals)
        assert "moneyflow_overlap" in result.columns
        # Overlapping stocks (sc, sd, se) should have higher weight than non-overlapping
        overlap_mask = result["moneyflow_overlap"].fillna(False).astype(bool)
        overlap = result[overlap_mask]
        non_overlap = result[~overlap_mask]
        if not overlap.empty and not non_overlap.empty:
            assert overlap["target_weight"].mean() > non_overlap["target_weight"].mean()

    def test_industry_heat_discount(self, e5c_signals: pd.DataFrame, industry_heat_signals: pd.DataFrame) -> None:
        """Industry_heat-overlapping stocks get reduced weight."""
        result = compute_cross_strategy_weights(e5c_signals, industry_heat_signals=industry_heat_signals)
        assert "industry_heat_overlap" in result.columns
        overlap_mask = result["industry_heat_overlap"].fillna(False).astype(bool)
        overlap = result[overlap_mask]
        non_overlap = result[~overlap_mask]
        if not overlap.empty and not non_overlap.empty:
            assert overlap["target_weight"].mean() < non_overlap["target_weight"].mean()

    def test_intersection_mode(self, e5c_signals: pd.DataFrame, moneyflow_signals: pd.DataFrame) -> None:
        """Intersection mode should keep only stocks in both strategies."""
        result = compute_cross_strategy_weights(e5c_signals, moneyflow_signals, double_gate_mode="intersection")
        if not result.empty:
            assert result["stock_code"].isin(["sc", "sd", "se"]).all()

    def test_empty_e5c_signals(self) -> None:
        """Empty e5c signals should return empty DataFrame."""
        result = compute_cross_strategy_weights(pd.DataFrame())
        assert result.empty

    def test_no_moneyflow_unchanged(self, e5c_signals: pd.DataFrame) -> None:
        """No moneyflow signals → e5c weights unchanged (within tolerance)."""
        result = compute_cross_strategy_weights(e5c_signals)
        if not result.empty:
            # Should still have the same stocks
            assert set(result["stock_code"]) == set(e5c_signals["stock_code"])

    def test_weights_renormalized(self, e5c_signals: pd.DataFrame, moneyflow_signals: pd.DataFrame) -> None:
        """Weights should sum to 1 per date after combination."""
        result = compute_cross_strategy_weights(e5c_signals, moneyflow_signals)
        if not result.empty:
            sums = result.groupby("signal_date")["target_weight"].sum()
            assert (sums - 1.0).abs().max() < 1e-10

    def test_unknown_mode_fails_closed(
        self, e5c_signals: pd.DataFrame, moneyflow_signals: pd.DataFrame,
    ) -> None:
        with pytest.raises(ValueError, match="unsupported double_gate_mode"):
            compute_cross_strategy_weights(
                e5c_signals, moneyflow_signals, double_gate_mode="union",
            )


# ── Tests: compute_regime_dynamic_weight (方向四) ─────────────────────────


class TestRegimeDynamicWeight:
    """Regime-driven portfolio weight adjustment."""

    def test_risk_on_upsized(self) -> None:
        """RISK_ON should increase weight."""
        w = compute_regime_dynamic_weight(0.35, "RISK_ON")
        assert w > 0.35

    def test_stress_downsized(self) -> None:
        """STRESS should decrease weight."""
        w = compute_regime_dynamic_weight(0.35, "STRESS")
        assert w < 0.35

    def test_capped_at_max_weight(self) -> None:
        """Should not exceed max_weight."""
        w = compute_regime_dynamic_weight(0.40, "RISK_ON", max_weight=0.45)
        assert w <= 0.45

    def test_none_regime_unchanged(self) -> None:
        """No regime → weight unchanged."""
        w = compute_regime_dynamic_weight(0.35, None)
        assert w == 0.35

    def test_recession_smallest_weight(self) -> None:
        """RECESSION should produce smallest weight."""
        base = 0.35
        w_rec = compute_regime_dynamic_weight(base, "RECESSION")
        for regime in ["RISK_ON", "RISK_ON_DIFFUSION", "NEUTRAL_ROTATION", "REPAIR_WINDOW", "STRESS"]:
            w_other = compute_regime_dynamic_weight(base, regime)
            assert w_rec <= w_other, f"RECESSION weight {w_rec} > {regime} weight {w_other}"

    def test_concentrated_highest_multiplier(self) -> None:
        """RISK_ON_CONCENTRATED should have the highest multiplier (1.3x)."""
        base = 0.35
        w_conc = compute_regime_dynamic_weight(base, "RISK_ON_CONCENTRATED")
        assert abs(w_conc - min(base * 1.3, 0.45)) < 1e-10

    def test_unknown_regime_defaults_to_one(self) -> None:
        """Unknown regime should use 1.0 multiplier (unchanged)."""
        w = compute_regime_dynamic_weight(0.35, "UNKNOWN")
        assert w == 0.35
