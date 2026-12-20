"""Simulation, accounting and risk checks for the in-process runtime."""

from .accounting import calendarize_daily, daily_pnl
from .forensics_gate import (
    CODE_TO_GATE_ACTION,
    GATE_ACTION_TO_CODE,
    apply_forensics_gate,
    encode_gate_action,
    filter_pit_forensics,
)
from .risk import validate_risk_budget, write_risk_budget_violations
from .simulator import ExecutionConfig, _next_bar, apply_execution
from .small_cap_adapter import (
    SmallCapConfig,
    adapt_small_cap_targets,
    build_small_cap_rebalance_plan,
)

__all__ = [
    "CODE_TO_GATE_ACTION",
    "ExecutionConfig",
    "GATE_ACTION_TO_CODE",
    "SmallCapConfig",
    "_next_bar",
    "adapt_small_cap_targets",
    "apply_execution",
    "apply_forensics_gate",
    "build_small_cap_rebalance_plan",
    "calendarize_daily",
    "daily_pnl",
    "encode_gate_action",
    "filter_pit_forensics",
    "validate_risk_budget",
    "write_risk_budget_violations",
]
