"""Tests for industry_composite_rotation.py (industry_composite_rotation_v1)."""
from __future__ import annotations
from pathlib import Path
import pandas as pd, pytest
from short_alpha_admission.strategies.industry_composite_rotation import build_industry_composite_rotation, STRATEGY_VERSION
from short_alpha_admission.pit import validate_known_at
from tests._batch3_fixtures import Batch3Provider, EmptyProvider


@pytest.fixture
def provider():
    return Batch3Provider()

@pytest.fixture
def project_root(tmp_path):
    return tmp_path


class TestBuild:
    def test_default_build(self, provider, project_root):
        sig, daily = build_industry_composite_rotation(project_root, "2024-01-01", "2024-06-30", data_provider=provider)
        assert not sig.empty and not daily.empty
        assert daily["strategy_id"].iloc[0] == "industry_composite_rotation_v1"
        assert daily["strategy_version"].iloc[0] == STRATEGY_VERSION

    def test_weights_sum_to_one(self, provider, project_root):
        sig, _ = build_industry_composite_rotation(project_root, "2024-01-01", "2024-06-30", data_provider=provider)
        if not sig.empty:
            s = sig.groupby("signal_date")["target_weight"].sum()
            assert s.between(0.99, 1.01).all()

    def test_empty_panel(self, project_root):
        sig, daily = build_industry_composite_rotation(project_root, "2024-01-01", "2024-06-30", data_provider=EmptyProvider())
        assert sig.empty and daily.empty

    def test_needs_industry_data(self, project_root):
        prov = Batch3Provider(with_industry=False)
        sig, daily = build_industry_composite_rotation(project_root, "2024-01-01", "2024-06-30", data_provider=prov)
        # No industry membership -> all UNKNOWN -> excluded -> empty board.
        assert sig.empty


class TestPIT:
    def test_known_at_not_in_future(self, provider, project_root):
        sig, _ = build_industry_composite_rotation(project_root, "2024-01-01", "2024-06-30", data_provider=provider)
        if not sig.empty:
            assert validate_known_at(sig).empty


class TestRegistry:
    def test_resolves(self):
        from short_alpha_admission.registry import resolve_registry
        specs = resolve_registry(Path(__file__).resolve().parent.parent, strategy_ids=["industry_composite_rotation_v1"])
        assert len(specs) == 1 and specs[0].card_path.exists()
        assert specs[0].hold_days == 20
