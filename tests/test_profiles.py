"""Tests for profiles.py — ParameterProfile, build_default_profile, profile_hash.

Item 1c — ParameterProfile Archive Object.
"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path


_HERE = Path(__file__).resolve().parent.parent
_SRC = _HERE / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from short_alpha_admission.profiles import (
    ParameterProfile,
    build_default_profile,
    profile_hash,
)


# ── Tests: ParameterProfile ──────────────────────────────────────────────

class TestParameterProfile:
    """ParameterProfile class — frozen profile object."""

    def test_basic_creation(self):
        p = ParameterProfile(
            profile_id="test_v1",
            strategy_id="test_strategy",
            strategy_version="v1",
            parameters={"top_n": 50, "threshold": 2.0},
        )
        assert p.profile_id == "test_v1"
        assert p.strategy_id == "test_strategy"
        assert p.strategy_version == "v1"
        assert p.parameters == {"top_n": 50, "threshold": 2.0}
        assert p.status == "approved"
        assert p.eligible_regimes == ()
        assert p.forbidden_regimes == ()
        assert p.evidence_run_id == ""

    def test_to_dict(self):
        p = ParameterProfile(
            profile_id="test_v1",
            strategy_id="test_strategy",
            strategy_version="v1",
            parameters={"top_n": 50},
            eligible_regimes=("RISK_ON_DIFFUSION",),
            evidence_run_id="run_001",
        )
        d = p.to_dict()
        assert d["profile_id"] == "test_v1"
        assert d["parameters"]["top_n"] == 50
        assert "parameter_hash" in d
        assert d["status"] == "approved"

    def test_parameter_hash_deterministic(self):
        p1 = ParameterProfile("p1", "s1", "v1", {"top_n": 50, "threshold": 2.0})
        p2 = ParameterProfile("p2", "s1", "v1", {"top_n": 50, "threshold": 2.0})
        assert p1.parameter_hash() == p2.parameter_hash()

    def test_parameter_hash_changes_with_params(self):
        p1 = ParameterProfile("p1", "s1", "v1", {"top_n": 50})
        p2 = ParameterProfile("p2", "s1", "v1", {"top_n": 100})
        assert p1.parameter_hash() != p2.parameter_hash()

    def test_parameters_return_copy(self):
        p = ParameterProfile("p1", "s1", "v1", {"top_n": 50})
        params = p.parameters
        params["top_n"] = 100
        # Original should not be affected
        assert p.parameters["top_n"] == 50

    def test_approved_at_default(self):
        p = ParameterProfile("p1", "s1", "v1", {"top_n": 50})
        assert isinstance(p.approved_at, datetime)

    def test_retired_status(self):
        p = ParameterProfile("p1", "s1", "v2", {"top_n": 50}, status="retired")
        assert p.status == "retired"


# ── Tests: build_default_profile ─────────────────────────────────────────

class TestBuildDefaultProfile:
    """build_default_profile() — from card-defined parameters."""

    def test_basic_profile(self):
        raw_card = {
            "signal_definition": {
                "top_n": 50,
                "entry_threshold": 2.0,
                "exit_threshold": 0.5,
            },
            "gate": {"on_threshold": 1.5, "off_threshold": 0.8},
            "risk_budget": {
                "max_portfolio_weight": 0.25,
                "max_single_name_weight": 0.05,
            },
        }
        p = build_default_profile("test_strat", "v1", raw_card)
        assert p.strategy_id == "test_strat"
        assert p.profile_id == "default_test_strat_v1"
        assert p.parameters["top_n"] == 50
        assert p.parameters["entry_threshold"] == 2.0
        assert p.parameters["gate_on_threshold"] == 1.5
        assert p.parameters["max_portfolio_weight"] == 0.25
        assert p.parameters["max_single_name_weight"] == 0.05

    def test_empty_card(self):
        p = build_default_profile("test_strat", "v1", {})
        assert p.parameters == {}

    def test_minimal_card(self):
        raw_card = {
            "signal_definition": {"top_n": 30},
        }
        p = build_default_profile("test_strat", "v1", raw_card)
        assert p.parameters == {"top_n": 30}

    def test_evidence_run_id(self):
        p = build_default_profile("test_strat", "v1", {})
        assert p.evidence_run_id == "card_default"

    def test_status_approved(self):
        p = build_default_profile("test_strat", "v1", {})
        assert p.status == "approved"


# ── Tests: profile_hash ──────────────────────────────────────────────────

class TestProfileHash:
    """profile_hash() — SHA256 of serialized profile."""

    def test_hash_is_string(self):
        p = ParameterProfile("p1", "s1", "v1", {"top_n": 50})
        h = profile_hash(p)
        assert isinstance(h, str)
        assert len(h) == 64

    def test_hash_changes_with_params(self):
        p1 = ParameterProfile("p1", "s1", "v1", {"top_n": 50})
        p2 = ParameterProfile("p2", "s1", "v1", {"top_n": 100})
        assert profile_hash(p1) != profile_hash(p2)

    def test_hash_deterministic(self):
        p = ParameterProfile("p1", "s1", "v1", {"top_n": 50, "threshold": 2.0})
        assert profile_hash(p) == profile_hash(p)
