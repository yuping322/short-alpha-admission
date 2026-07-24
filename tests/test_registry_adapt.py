"""Tests for the registry builder unification (REGISTRY_BUILDER_UNIFICATION.md).

Covers the _adapt adapter, the Builder protocol conformance of every
registered spec, the A/B-class forwarding bindings, and the preserved
C-class post-processing logic — all without touching market data.
"""

from __future__ import annotations

import inspect
import sys
from pathlib import Path

import pandas as pd
import pytest

_HERE = Path(__file__).resolve().parent.parent
_SRC = _HERE / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import short_alpha_admission.registry as registry_mod
from short_alpha_admission import strategies
from short_alpha_admission.registry import (
    _adapt,
    _build_e5c,
    _build_industry_heat_v2,
    _build_industry_heat_v3,
    _build_industry_heat_v4,
    _make_e5c_variant_builder,
    build_registry,
)

PROJECT_ROOT = _HERE

# Specs whose builder keeps bespoke post-processing (strategy_id /
# strategy_version rewrites) and must never be collapsed into _adapt.
C_CLASS_SPECS = {"e5c", "industry_heat_v2", "industry_heat_v3", "industry_heat_v4"}

# Specs registered with a direct reference to a strategies.build_xxx
# function (no wrapper at all).
DIRECT_SPECS = {"f7_f15_resonance", "f7_f15_resonance_v8"}

# B-class: _adapt with fixed kwargs bound at registration time.
EXPECTED_FIXED_KWARGS = {
    "lhb_overlay": {"variant": "multi_vote_any_two"},
    "lhb_enhancement": {"variant": "s_grade"},
    "cgo_disposition_v1": {"hold_days": 5},
    "cgo_disposition_v1_d10": {"hold_days": 10},
    "limit_up_leader_v1": {"require_market_gate": False},
    "limit_up_leader_gated_v1": {"require_market_gate": True},
}


def _registry():
    return build_registry(PROJECT_ROOT)


def _adapt_bindings(builder):
    """Extract (fn, fixed_kwargs) captured in an _adapt closure."""
    assert builder.__closure__ is not None, f"{builder!r} is not a closure"
    ns = dict(zip(builder.__code__.co_freevars, (c.cell_contents for c in builder.__closure__)))
    return ns["fn"], ns["fixed_kwargs"]


def _synthetic_frames():
    signals = pd.DataFrame({
        "strategy_id": ["orig_id"],
        "strategy_version": ["orig_version"],
        "stock_code": ["000001.SZ"],
    })
    obs = pd.DataFrame({
        "strategy_id": ["orig_id"],
        "strategy_version": ["orig_version"],
        "stock_code": ["000001.SZ"],
    })
    return signals, obs


# ── _adapt unit behaviour ────────────────────────────────────────────────

class TestAdapt:
    def test_forwards_positional_and_provider_args(self):
        calls = []

        def fake(root, start, end, *, data_provider, **kwargs):
            calls.append((root, start, end, data_provider, kwargs))
            return "signals", "obs"

        builder = _adapt(fake)
        provider = object()
        result = builder(Path("/root"), "2025-01-01", "2025-03-31", data_provider=provider)

        assert result == ("signals", "obs")
        assert calls == [(Path("/root"), "2025-01-01", "2025-03-31", provider, {})]

    def test_binds_fixed_kwargs(self):
        calls = []

        def fake(root, start, end, *, data_provider, **kwargs):
            calls.append(kwargs)
            return pd.DataFrame(), pd.DataFrame()

        builder = _adapt(fake, variant="multi_vote_any_two")
        builder(Path("/r"), "2025-01-01", None, data_provider=object())

        assert calls == [{"variant": "multi_vote_any_two"}]

    def test_caller_kwargs_override_fixed_kwargs(self):
        calls = []

        def fake(root, start, end, *, data_provider, **kwargs):
            calls.append(kwargs)
            return pd.DataFrame(), pd.DataFrame()

        builder = _adapt(fake, hold_days=5)
        builder(Path("/r"), "2025-01-01", None, data_provider=object(), hold_days=10)

        assert calls == [{"hold_days": 10}]

    def test_name_reflects_wrapped_function(self):
        def build_something(root, start, end, *, data_provider):
            return pd.DataFrame(), pd.DataFrame()

        assert _adapt(build_something).__name__ == "_adapt_build_something"

    def test_data_provider_is_keyword_only(self):
        def fake(root, start, end, *, data_provider, **kwargs):
            return pd.DataFrame(), pd.DataFrame()

        builder = _adapt(fake)
        with pytest.raises(TypeError):
            builder(Path("/r"), "2025-01-01", None, object())


# ── Builder protocol conformance across the whole registry ───────────────

class TestBuilderProtocolConformance:
    def test_every_spec_builder_accepts_builder_protocol_call(self):
        registry = _registry()
        assert len(registry) == 104
        for key, spec in registry.items():
            sig = inspect.signature(spec.builder)
            try:
                sig.bind(Path("/root"), "2025-01-01", None, data_provider=object())
            except TypeError as exc:
                pytest.fail(f"{key}: builder does not conform to Builder protocol: {exc}")

    def test_registry_partitions_into_known_builder_kinds(self):
        """Every spec is exactly one of: C-class, direct, e5c variant, _adapt."""
        for key, spec in _registry().items():
            is_c = key in C_CLASS_SPECS
            is_direct = key in DIRECT_SPECS
            is_variant = key.startswith("e5c_")
            is_adapted = spec.builder.__name__.startswith("_adapt_")
            kinds = sum([is_c, is_direct, is_variant, is_adapted])
            assert kinds == 1, f"{key}: unexpected builder kind for {spec.builder!r}"


# ── A/B-class forwarding bindings ────────────────────────────────────────

class TestAdaptedBindings:
    def test_adapted_builders_wrap_strategies_functions(self):
        for key, spec in _registry().items():
            if not spec.builder.__name__.startswith("_adapt_"):
                continue
            fn, _ = _adapt_bindings(spec.builder)
            expected_name = spec.builder.__name__[len("_adapt_"):]
            assert fn.__name__ == expected_name, key
            assert fn.__module__.startswith("short_alpha_admission.strategies"), key
            assert getattr(strategies, expected_name) is fn, key

    def test_b_class_fixed_kwargs(self):
        registry = _registry()
        for key, expected in EXPECTED_FIXED_KWARGS.items():
            _, fixed = _adapt_bindings(registry[key].builder)
            assert fixed == expected, key

    def test_a_class_has_no_fixed_kwargs(self):
        registry = _registry()
        adapted = {
            key for key, spec in registry.items()
            if spec.builder.__name__.startswith("_adapt_")
        }
        assert adapted - set(EXPECTED_FIXED_KWARGS), "no pure-forwarding specs found"
        for key in adapted - set(EXPECTED_FIXED_KWARGS):
            _, fixed = _adapt_bindings(registry[key].builder)
            assert fixed == {}, key

    def test_b_class_kwargs_reach_underlying_builder(self, monkeypatch):
        """cgo_disposition_v1/v1_d10 share one strategies builder; the fixed
        hold_days is the only thing distinguishing them."""
        calls = []

        def fake(root, start, end, *, data_provider, hold_days=None):
            calls.append(hold_days)
            return pd.DataFrame(), pd.DataFrame()

        builder_d5 = _adapt(fake, hold_days=5)
        builder_d10 = _adapt(fake, hold_days=10)
        provider = object()
        builder_d5(Path("/r"), "2025-01-01", None, data_provider=provider)
        builder_d10(Path("/r"), "2025-01-01", None, data_provider=provider)

        assert calls == [5, 10]


# ── Preserved C-class / direct builders ──────────────────────────────────

class TestPreservedBuilders:
    def test_c_class_builders_are_not_adapted(self):
        registry = _registry()
        assert registry["e5c"].builder is _build_e5c
        assert registry["industry_heat_v2"].builder is _build_industry_heat_v2
        assert registry["industry_heat_v3"].builder is _build_industry_heat_v3
        assert registry["industry_heat_v4"].builder is _build_industry_heat_v4

    def test_direct_builders_reference_strategies_functions(self):
        registry = _registry()
        assert registry["f7_f15_resonance"].builder is strategies.build_f7_f15_resonance
        assert registry["f7_f15_resonance_v8"].builder is strategies.build_f7_f15_resonance_v8

    def test_e5c_variants_use_variant_factory(self):
        registry = _registry()
        variants = [k for k in registry if k.startswith("e5c_")]
        assert len(variants) > 30
        for key in variants:
            builder = registry[key].builder
            assert builder.__name__.startswith("_build_e5c_variant_"), key
            vname = key[len("e5c_"):]
            assert builder.__name__ == f"_build_e5c_variant_{vname}", key

    def test_forwarding_wrappers_are_deleted(self):
        removed = [
            "_build_lhb",  # legacy no-provider dead code
            "_build_moneyflow", "_build_structure", "_build_mf_confirm",
            "_build_flow_netmf", "_build_flow_calm",
            "_build_pure_small_mv", "_build_industry_heat",
            "_build_limit_up_leader", "_build_limit_up_leader_gated",
        ]
        for name in removed:
            assert not hasattr(registry_mod, name), name
        leftover = [
            name for name in dir(registry_mod)
            if name.startswith("_build_") and name.endswith("_provider")
        ]
        assert leftover == []


# ── C-class post-processing equivalence ──────────────────────────────────

class TestE5cPostProcessing:
    def test_rewrites_identity_and_forwards_fixed_kwargs(self, monkeypatch):
        calls = []
        signals, obs = _synthetic_frames()

        def fake(root, start, end, *, data_provider, **kwargs):
            calls.append(kwargs)
            return signals.copy(), obs.copy()

        monkeypatch.setattr(registry_mod, "build_e5c", fake)
        out_signals, out_obs = _build_e5c(
            Path("/r"), "2025-01-01", None, data_provider=object(),
        )

        assert calls == [{
            "variant": "e5c",
            "top_n": 30,
            "capacity_adaptation": True,
            "enforce_industry": True,
        }]
        assert out_signals["strategy_id"].tolist() == ["e5c"]
        assert out_signals["strategy_version"].tolist() == ["d10_v2_top30"]
        assert out_obs["strategy_version"].tolist() == ["d10_v2_top30"]
        # inputs are not mutated in place
        assert signals["strategy_id"].tolist() == ["orig_id"]

    def test_empty_frames_pass_through_without_rewrite(self, monkeypatch):
        def fake(root, start, end, *, data_provider, **kwargs):
            return pd.DataFrame(), pd.DataFrame()

        monkeypatch.setattr(registry_mod, "build_e5c", fake)
        out_signals, out_obs = _build_e5c(
            Path("/r"), "2025-01-01", None, data_provider=object(),
        )
        assert out_signals.empty
        assert out_obs.empty


class TestIndustryHeatPostProcessing:
    @pytest.mark.parametrize(
        "builder,expected_id,expected_version",
        [
            (_build_industry_heat_v2, "industry_heat_v2", "tradable_diffusion_v2"),
            (_build_industry_heat_v3, "industry_heat_v3", "tradable_diffusion_v3"),
        ],
    )
    def test_enhanced_based_rewrites(self, monkeypatch, builder, expected_id, expected_version):
        signals, obs = _synthetic_frames()

        def fake(root, start, end, *, data_provider):
            return signals.copy(), obs.copy()

        monkeypatch.setattr(registry_mod, "build_industry_heat_enhanced", fake)
        out_signals, out_obs = builder(Path("/r"), "2025-01-01", None, data_provider=object())

        assert out_signals["strategy_id"].tolist() == [expected_id]
        assert out_signals["strategy_version"].tolist() == [expected_version]
        assert out_obs["strategy_id"].tolist() == [expected_id]

    def test_v4_rewrites_id_only(self, monkeypatch):
        signals, obs = _synthetic_frames()

        def fake(root, start, end, *, data_provider):
            return signals.copy(), obs.copy()

        monkeypatch.setattr(registry_mod, "build_industry_heat_v4", fake)
        out_signals, out_obs = _build_industry_heat_v4(
            Path("/r"), "2025-01-01", None, data_provider=object(),
        )

        assert out_signals["strategy_id"].tolist() == ["industry_heat_v4"]
        assert out_obs["strategy_id"].tolist() == ["industry_heat_v4"]
        # version column is left untouched for v4
        assert out_signals["strategy_version"].tolist() == ["orig_version"]


class TestE5cVariantFactory:
    def test_rewrites_identity_per_variant(self, monkeypatch):
        signals, obs = _synthetic_frames()
        calls = []

        def fake(root, start, end, *, data_provider, **kwargs):
            calls.append(kwargs)
            return signals.copy(), obs.copy()

        monkeypatch.setattr(registry_mod, "build_e5c", fake)
        builder = _make_e5c_variant_builder("a_plus")
        out_signals, out_obs = builder(Path("/r"), "2025-01-01", None, data_provider=object())

        assert builder.__name__ == "_build_e5c_variant_a_plus"
        assert calls == [{
            "variant": "a_plus",
            "capacity_adaptation": True,
            "regime_map": None,
            "enforce_industry": True,
        }]
        assert out_signals["strategy_id"].tolist() == ["e5c_a_plus"]
        assert out_signals["strategy_version"].tolist() == ["d10_a_plus"]

    def test_variant_builder_empty_signals_safe(self, monkeypatch):
        def fake(root, start, end, *, data_provider, **kwargs):
            return pd.DataFrame(), pd.DataFrame()

        monkeypatch.setattr(registry_mod, "build_e5c", fake)
        builder = _make_e5c_variant_builder("a_plus")
        out_signals, _ = builder(Path("/r"), "2025-01-01", None, data_provider=object())
        assert out_signals.empty

    def test_variant_factory_distinct_instances(self):
        b1 = _make_e5c_variant_builder("a_plus")
        b2 = _make_e5c_variant_builder("value_gate")
        assert b1 is not b2
        assert b1.__name__ != b2.__name__
