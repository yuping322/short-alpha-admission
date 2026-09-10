"""Contract tests for the deliberately small default paper roster."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from short_alpha_admission.config import validate_config
from short_alpha_admission.plugins.configs import run_config


_PROJECT = Path(__file__).resolve().parents[1]


def test_paper_roster_v1_is_the_default_runnable_universe():
    config = run_config("paper_roster_v1", project_root=_PROJECT)
    validate_config(config)
    assert config.output_root == _PROJECT / "var" / "short_alpha_review" / "runs"
    assert config.extra["admission"]["forward_paper_book"].endswith(
        "forward_paper_daily_v9_standalone_v1"
    )

    active = [
        item for item in config.allocations
        if item.participation_role == "ALLOCATED"
    ]
    shadow = [
        item for item in config.allocations
        if item.participation_role == "OBSERVATION"
    ]

    assert len(active) == 8
    assert len(shadow) == 9
    assert {item.family_id for item in config.allocations} >= {
        "e5c", "industry_heat", "repair", "small_cap", "lhb",
    }
    assert all(item.allocation == 0.0 for item in shadow)
    assert sum(item.allocation for item in active) == 0.72


def test_config_rejects_non_finite_allocation():
    config = run_config("paper_roster_v1", project_root=_PROJECT)
    allocations = (
        replace(config.allocations[0], allocation=float("nan")),
        *config.allocations[1:],
    )

    with pytest.raises(ValueError, match="finite and non-negative"):
        validate_config(replace(config, allocations=allocations))


def test_config_rejects_negative_execution_cost():
    config = run_config("paper_roster_v1", project_root=_PROJECT)
    scenarios = (
        replace(config.scenarios[0], one_way_cost=-0.01),
        *config.scenarios[1:],
    )

    with pytest.raises(ValueError, match="one-way cost"):
        validate_config(replace(config, scenarios=scenarios))
