from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from pathlib import Path

import pandas as pd

from short_alpha_admission.artifacts import source_tree_hash, write_json
from short_alpha_admission.config import RunConfig, config_payload, config_sha256
from short_alpha_admission.infrastructure.files import atomic_write_csv, sha256_file
from short_alpha_admission.market_data import DataRequest, local_provider_from_config
from short_alpha_admission.plugins.policies import resolve_policy
import yaml


def research_activation_plan(
    regime_history: pd.DataFrame,
    strategy_versions: dict[str, str],
    policy_path: Path | dict,
) -> pd.DataFrame:
    """Build a regime-conditioned activation plan from regime history."""
    if regime_history.empty:
        return pd.DataFrame()
    policy = (
        dict(policy_path)
        if isinstance(policy_path, dict)
        else yaml.safe_load(policy_path.read_text(encoding="utf-8")) if policy_path.exists() else {}
    )
    policy = policy if isinstance(policy, dict) else {}
    strategies = policy.get("strategies", {}) or {}
    evidence_class = str(policy.get("evidence_class", "research_counterfactual"))
    gate_mode = (
        "forward_holdout_candidate"
        if evidence_class == "forward_holdout_candidate"
        else "research_counterfactual"
    )
    regime = regime_history.copy()
    regime["trade_date"] = pd.to_datetime(regime["trade_date"], errors="coerce")
    regime = regime.dropna(subset=["trade_date"]).sort_values("trade_date")
    rows = []
    for date, status in regime[["trade_date", "status"]].itertuples(index=False):
        for sid, version in strategy_versions.items():
            strategy_rule = strategies.get(sid, {}) or {}
            rule = (strategy_rule.get("rules", {}) or {}).get(str(status), {}) or {}
            enabled = bool(rule.get("enabled", False))
            rows.append({
                "trade_date": date,
                "strategy_id": sid,
                "strategy_version": version,
                "weight_multiplier": float(rule.get("weight_multiplier", 0.0)) if enabled else 0.0,
                "regime_status": str(status),
                "enabled": enabled,
                "gate_mode": gate_mode,
                "policy_version": policy.get("policy_version", "unknown"),
            })
    return pd.DataFrame(rows)


def _canonical_sha(value: object) -> str:
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def run_regime_check(
    *, project_root: Path, data_root: Path, trade_date: str,
    config: RunConfig, policy: dict, policy_id: str, output: Path,
) -> Path:
    provider_root = data_root.parent if data_root.name == "data" else data_root
    provider = local_provider_from_config(provider_root, project_root, config.data)
    codes = provider.universe("csi1000", as_of=trade_date)
    start = (pd.Timestamp(trade_date) - timedelta(days=180)).strftime("%Y-%m-%d")
    request = DataRequest.build(start=start, end=trade_date, stock_codes=codes or None)
    prices = provider.read("stock_daily", request)
    limits = provider.read("stk_limit", request)
    if prices.empty:
        raise RuntimeError(f"stock_daily has no rows through {trade_date}")
    prices = prices.copy()
    prices["trade_date"] = pd.to_datetime(prices["trade_date"])
    if not limits.empty:
        limits = limits.copy()
        limits["trade_date"] = pd.to_datetime(limits["trade_date"])
        prices = prices.merge(
            limits[["stock_code", "trade_date", "up_limit", "down_limit"]],
            on=["stock_code", "trade_date"], how="left",
        )
    latest = prices[prices["trade_date"].eq(pd.Timestamp(trade_date))]
    universe_count = len(codes or [])
    price_count = int(latest["stock_code"].nunique()) if not latest.empty else 0
    limit_count = int(latest.dropna(subset=["up_limit", "down_limit"])["stock_code"].nunique()) \
        if {"up_limit", "down_limit"}.issubset(latest.columns) else 0
    price_coverage = price_count / universe_count if universe_count else 0.0
    limit_coverage = limit_count / universe_count if universe_count else 0.0
    health = "BLOCK" if price_coverage < .80 else "WARN" if price_coverage < .95 or limit_coverage < .80 else "PASS"
    regime_module = resolve_policy("regime")
    snapshot = regime_module.market_snapshot(prices, trade_date)
    snapshot.update({
        "health_status": health,
        "source_coverage": {
            "universe_count": universe_count, "stock_daily_codes": price_count,
            "stk_limit_codes": limit_count, "stock_daily_coverage": price_coverage,
            "stk_limit_coverage": limit_coverage,
        },
    })
    versions = {item.strategy_id: str(item.version or "") for item in config.allocations if item.is_runnable}
    history = pd.DataFrame([{"trade_date": pd.Timestamp(trade_date), "status": snapshot.get("status", "UNKNOWN")}])
    activation = research_activation_plan(history, versions, policy)
    if activation.empty:
        activation = pd.DataFrame(columns=[
            "trade_date", "strategy_id", "strategy_version", "regime_status",
            "enabled", "weight_multiplier", "gate_mode", "policy_version",
            "policy_frozen_before", "recommended_action", "paper_observation_status",
        ])
    else:
        activation["recommended_action"] = activation["regime_status"].map({
            "STRESS": "PAUSE", "RISK_ON_DIFFUSION": "CANDIDATE",
        }).fillna("WATCH")
        activation["paper_observation_status"] = "BLOCKED_PENDING_REVIEW"
    output.mkdir(parents=True, exist_ok=True)
    write_json(output / "regime_snapshot.json", snapshot)
    atomic_write_csv(activation, output / "activation_candidate_plan.csv")
    data_snapshot = provider.snapshot()
    manifest = {
        "schema_version": "regime_check/2.0", "trade_date": trade_date,
        "status": health, "health_status": health,
        "config_id": config.extra.get("config_id"),
        "config_schema_version": "runtime_config/2.0",
        "config_sha256": config_sha256(config),
        "resolved_config": config_payload(config),
        "policy_id": policy_id, "policy_sha256": _canonical_sha(policy),
        "runtime_source_sha256": source_tree_hash(project_root / "src"),
        "data_snapshot_sha256": data_snapshot.get("snapshot_sha256"),
        "regime_status": snapshot.get("status"),
        "artifacts": {
            "regime_snapshot.json": sha256_file(output / "regime_snapshot.json"),
            "activation_candidate_plan.csv": sha256_file(output / "activation_candidate_plan.csv"),
        },
    }
    write_json(output / "manifest.json", manifest)
    return output


__all__ = ["run_regime_check"]
