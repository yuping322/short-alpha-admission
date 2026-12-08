from pathlib import Path

from short_alpha_admission.plugins.configs import run_config
from short_alpha_admission.plugins.registry import build_registry, resolve_registry


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_registry_strategy_ids_are_unique() -> None:
    registry = build_registry(PROJECT_ROOT)
    assert len(registry) == 117
    assert len({spec.strategy_id for spec in registry.values()}) == len(registry)
    resolve_registry(PROJECT_ROOT, list(registry))


def test_unified_inventory_has_no_candidate_book_or_superseded_rows() -> None:
    config = run_config("unified_portfolio_v1", project_root=PROJECT_ROOT)
    assert len(config.allocations) == 117
    assert not any(item.disabled_reason == "archived" for item in config.allocations)
    assert sum(item.participation_role == "ALLOCATED" for item in config.allocations) == 0
    assert sum(item.enabled for item in config.allocations) == 57
    assert sum(item.disabled_reason == "data_blocked" for item in config.allocations) == 0
    assert sum(item.disabled_reason == "error_blocked" for item in config.allocations) == 1
    assert sum(item.disabled_reason == "rejected" for item in config.allocations) == 4
    assert sum(item.disabled_reason == "exact_duplicate" for item in config.allocations) == 4
    assert sum(item.disabled_reason == "oos_failed_2026" for item in config.allocations) == 10
    assert sum(item.disabled_reason == "research_only" for item in config.allocations) == 41
    assert sum(item.disabled_reason == "superseded" for item in config.allocations) == 0
    import pytest
    with pytest.raises(KeyError, match="forward_paper_candidates_v3"):
        run_config("forward_paper_candidates_v3", project_root=PROJECT_ROOT)


def test_active_unified_strategies_are_never_registered_as_research_only() -> None:
    config = run_config("unified_portfolio_v1", project_root=PROJECT_ROOT)
    registry = build_registry(PROJECT_ROOT)
    research_only = [
        item.strategy_id for item in config.allocations
        if item.participation_role == "ALLOCATED"
        and registry[item.strategy_id].metadata.get("evaluation_mode") == "factor_research"
    ]
    assert research_only == []


def test_formal_v9_has_one_capped_active_and_two_shadow_sleeves() -> None:
    config = run_config("forward_paper_daily_v9", project_root=PROJECT_ROOT)
    assert len(config.allocations) == 3
    assert [
        item.strategy_id for item in config.allocations
        if item.participation_role == "ALLOCATED"
    ] == ["micro_cap_core_v2"]
    assert sum(item.participation_role == "OBSERVATION" for item in config.allocations) == 2
    assert sum(item.allocation for item in config.allocations) == 0.10
