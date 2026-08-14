from __future__ import annotations

from dataclasses import dataclass

import pandas as pd
import pytest

from short_alpha_admission.control.allocation import allocation_ledger, resolve_base_allocations
from short_alpha_admission.config import (
    DataConfig,
    ExecutionScenario,
    PeriodSpec,
    RunConfig,
    StrategyAllocation,
)
from short_alpha_admission_extensions.policies.regime import activation_plan


@dataclass(frozen=True)
class Spec:
    strategy_id: str = "alpha"
    version: str = "v1"


@dataclass(frozen=True)
class Card:
    max_portfolio_weight: float | None = 0.4


def _config(weight: float = 0.3) -> RunConfig:
    scenario = ExecutionScenario("next_vwap_15bp_2pct", "next_vwap", 0.0015, 0.02, 1.0, 0.07)
    return RunConfig(
        schema_version="test", mode="admission", run_id="test", start="2025-01-01", end="2025-01-10",
        periods=PeriodSpec(), benchmark_id="csi1000", sleeve_mode="portfolio",
        allocations=(StrategyAllocation("alpha", "v1", weight),), scenarios=(scenario,),
        primary_scenario=scenario.scenario_id, capital_base_cny=1.0,
        block_st=True, block_suspended=True, block_limit_locked=True, data=DataConfig(),
    )


def test_config_weight_is_the_only_base_weight_source() -> None:
    resolved = resolve_base_allocations(_config(), [Spec()], [Card()])
    assert resolved["alpha"].base_weight == 0.3
    board = allocation_ledger(resolved)
    assert board.loc[0, "effective_weight"] == 0.3
    assert board.loc[0, "cash_weight"] == 0.7


def test_card_cap_is_a_hard_allocation_error() -> None:
    with pytest.raises(ValueError, match="exceeds card max"):
        resolve_base_allocations(_config(0.5), [Spec()], [Card()])


def test_activation_requires_promote_and_production_eligibility() -> None:
    decisions = pd.DataFrame([{"strategy_id": "alpha", "strategy_version": "v1", "admission_decision": "Promote"}])
    snapshot = {"trade_date": "2026-07-17", "status": "RISK_ON_DIFFUSION"}
    policy = {
        "minimum_admission_status": "Promote",
        "strategies": {"alpha": {"current_production_eligible": False, "rules": {
            "RISK_ON_DIFFUSION": {"enabled": True, "weight_multiplier": 1.2}
        }}},
    }
    blocked = activation_plan(snapshot, decisions, policy)
    assert not blocked.loc[0, "enabled"]
    assert "production_not_eligible" in blocked.loc[0, "hard_blocks"]
    policy["strategies"]["alpha"]["current_production_eligible"] = True
    enabled = activation_plan(snapshot, decisions, policy)
    assert enabled.loc[0, "enabled"]
    assert enabled.loc[0, "weight_multiplier"] == 1.2


def test_activation_accepts_three_stage_review_decision_and_blocks_no_decision() -> None:
    snapshot = {"trade_date": "2026-07-17", "status": "RISK_ON_DIFFUSION"}
    policy = {
        "minimum_admission_status": "Promote",
        "strategies": {"alpha": {"current_production_eligible": True, "rules": {
            "RISK_ON_DIFFUSION": {"enabled": True, "weight_multiplier": 1.0}
        }}},
    }
    ok = activation_plan(
        snapshot,
        pd.DataFrame([{"strategy_id": "alpha", "strategy_version": "v1", "review_decision": "OK"}]),
        policy,
    )
    assert bool(ok.loc[0, "enabled"])

    no_decision = activation_plan(
        snapshot,
        pd.DataFrame([{"strategy_id": "alpha", "strategy_version": "v1", "review_decision": "NO_DECISION"}]),
        policy,
    )
    assert not bool(no_decision.loc[0, "enabled"])
    assert "admission_not_validated" in no_decision.loc[0, "hard_blocks"]
