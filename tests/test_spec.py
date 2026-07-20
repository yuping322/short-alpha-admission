"""Tests for spec.py — RuntimeSpec, build_runtime_spec, validate_runtime_spec.

Item 1a — Card/Registry Single Source of Truth.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent.parent
_SRC = _HERE / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from short_alpha_admission.spec import (
    RuntimeSpec,
    build_runtime_spec,
    validate_runtime_spec,
)


# ── Fixtures ─────────────────────────────────────────────────────────────

@pytest.fixture
def card_with_risk_budget():
    """A StrategyCard-like object with risk_budget and basic fields."""
    class FakeCard:
        strategy_id = "test_strategy"
        version = "v1"
        sha256 = "abc123def456"
        hold_days = 5
        entry_model = "next_vwap"
        allowed_entry_models = frozenset(["next_vwap", "next_open"])
        raw = {
            "role": "Window",
            "hold_days": 5,
            "risk_budget": {
                "max_portfolio_weight": 0.25,
                "max_single_name_weight": 0.05,
                "max_industry_weight": 0.15,
            },
        }
    return FakeCard()


@pytest.fixture
def card_no_risk_budget():
    """StrategyCard-like object without risk_budget block."""
    class FakeCard:
        strategy_id = "test_strategy"
        version = "v1"
        sha256 = "abc123def456"
        hold_days = 5
        entry_model = "next_vwap"
        allowed_entry_models = frozenset(["next_vwap"])
        raw = {"role": "Window", "hold_days": 5}
    return FakeCard()


@pytest.fixture
def card_conflicting_hold_days():
    """Card with hold_days mismatch between attribute and raw."""
    class FakeCard:
        strategy_id = "test_strategy"
        version = "v1"
        sha256 = "abc123def456"
        hold_days = 5
        entry_model = "next_vwap"
        allowed_entry_models = frozenset(["next_vwap"])
        raw = {"role": "Window", "hold_days": 10}
    return FakeCard()


# ── Tests: RuntimeSpec construction ──────────────────────────────────────

class TestBuildRuntimeSpec:
    """build_runtime_spec() — from card/config/registry sources."""

    def test_basic_spec(self, card_with_risk_budget):
        spec = build_runtime_spec(card_with_risk_budget, 0.25, 0.25)
        assert isinstance(spec, RuntimeSpec)
        assert spec.strategy_id == "test_strategy"
        assert spec.strategy_version == "v1"
        assert spec.card_sha256 == "abc123def456"
        assert spec.allocation == 0.25
        assert spec.role == "Window"
        assert spec.hold_days == 5
        assert spec.entry_model == "next_vwap"
        assert spec.max_portfolio_weight == 0.25
        assert spec.max_single_name_weight == 0.05
        assert spec.max_industry_weight == 0.15
        assert len(spec.risk_budget_hash) == 64  # SHA256 hex

    def test_risk_budget_hash_deterministic(self, card_with_risk_budget):
        spec1 = build_runtime_spec(card_with_risk_budget, 0.25, 0.25)
        spec2 = build_runtime_spec(card_with_risk_budget, 0.25, 0.25)
        assert spec1.risk_budget_hash == spec2.risk_budget_hash

    def test_risk_budget_hash_changes_with_budget(self, card_with_risk_budget):
        spec1 = build_runtime_spec(card_with_risk_budget, 0.25, 0.25)
        card_with_risk_budget.raw["risk_budget"]["max_portfolio_weight"] = 0.30
        spec2 = build_runtime_spec(card_with_risk_budget, 0.30, 0.30)
        assert spec1.risk_budget_hash != spec2.risk_budget_hash

    def test_no_risk_budget(self, card_no_risk_budget):
        spec = build_runtime_spec(card_no_risk_budget, 0.25, 0.25)
        assert spec.max_portfolio_weight is None
        assert spec.max_single_name_weight is None
        assert spec.max_industry_weight is None
        assert len(spec.risk_budget_hash) == 64

    def test_config_allocation_is_authoritative(self, card_with_risk_budget):
        spec = build_runtime_spec(card_with_risk_budget, 0.25, 0.30, sleeve_mode="portfolio")
        assert spec.allocation == 0.25

    def test_allocation_standalone_allows_conflict(self, card_with_risk_budget):
        spec = build_runtime_spec(card_with_risk_budget, 0.25, 0.30, sleeve_mode="standalone")
        assert spec.allocation == 0.25

    def test_hold_days_conflict_raises(self, card_conflicting_hold_days):
        with pytest.raises(ValueError, match="hold_days mismatch"):
            build_runtime_spec(card_conflicting_hold_days, 0.25, 0.25)

    def test_spec_is_frozen(self, card_with_risk_budget):
        spec = build_runtime_spec(card_with_risk_budget, 0.25, 0.25)
        with pytest.raises(AttributeError):
            spec.hold_days = 10  # frozen dataclass


# ── Tests: RuntimeSpec validation ────────────────────────────────────────

class TestValidateRuntimeSpec:
    """validate_runtime_spec() — pre-run consistency checks."""

    def test_valid_spec(self, card_with_risk_budget):
        spec = build_runtime_spec(card_with_risk_budget, 0.25, 0.25)
        validate_runtime_spec(spec, sleeve_mode="portfolio")  # should not raise

    def test_missing_portfolio_weight_raises(self, card_no_risk_budget):
        spec = build_runtime_spec(card_no_risk_budget, 0.25, 0.25)
        with pytest.raises(ValueError, match="max_portfolio_weight is required"):
            validate_runtime_spec(spec, sleeve_mode="portfolio")

    def test_empty_allowed_entry_models_raises(self, card_with_risk_budget):
        spec = build_runtime_spec(card_with_risk_budget, 0.25, 0.25)
        spec_with_empty = RuntimeSpec(
            strategy_id=spec.strategy_id,
            strategy_version=spec.strategy_version,
            card_sha256=spec.card_sha256,
            allocation=spec.allocation,
            role=spec.role,
            hold_days=spec.hold_days,
            entry_model=spec.entry_model,
            allowed_entry_models=frozenset(),
            max_portfolio_weight=spec.max_portfolio_weight,
            max_single_name_weight=spec.max_single_name_weight,
            max_industry_weight=spec.max_industry_weight,
            risk_budget_hash=spec.risk_budget_hash,
        )
        with pytest.raises(ValueError, match="allowed_entry_models must not be empty"):
            validate_runtime_spec(spec_with_empty, sleeve_mode="portfolio")

    def test_non_positive_hold_days_raises(self, card_with_risk_budget):
        spec = build_runtime_spec(card_with_risk_budget, 0.25, 0.25)
        spec_with_zero_hold = RuntimeSpec(
            strategy_id=spec.strategy_id,
            strategy_version=spec.strategy_version,
            card_sha256=spec.card_sha256,
            allocation=spec.allocation,
            role=spec.role,
            hold_days=0,
            entry_model=spec.entry_model,
            allowed_entry_models=spec.allowed_entry_models,
            max_portfolio_weight=spec.max_portfolio_weight,
            max_single_name_weight=spec.max_single_name_weight,
            max_industry_weight=spec.max_industry_weight,
            risk_budget_hash=spec.risk_budget_hash,
        )
        with pytest.raises(ValueError, match="hold_days must be positive"):
            validate_runtime_spec(spec_with_zero_hold)

    def test_standalone_skips_portfolio_check(self, card_no_risk_budget):
        spec = build_runtime_spec(card_no_risk_budget, 0.25, 0.25)
        validate_runtime_spec(spec, sleeve_mode="standalone")
