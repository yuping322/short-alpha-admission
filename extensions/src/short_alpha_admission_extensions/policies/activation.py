from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .regime import activation_plan, market_snapshot


def load_activation_policy(path: Path | dict[str, Any]) -> dict[str, Any]:
    if isinstance(path, dict):
        return dict(path)
    if not path.exists():
        return {"schema_version": "strategy_activation/1.0", "policy_version": "missing", "strategies": {}}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def build_activation(prices, decisions, policy_path: Path | dict[str, Any], trade_date: str | None = None,
                     health_status: str = "PASS"):
    snapshot = market_snapshot(prices, trade_date)
    policy = load_activation_policy(policy_path)
    plan = activation_plan(snapshot, decisions, policy=policy, health_status=health_status)
    return snapshot, plan
