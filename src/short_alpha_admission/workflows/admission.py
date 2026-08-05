from __future__ import annotations

import json
import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from short_alpha_admission.execution.accounting import calendarize_daily, daily_pnl
from short_alpha_admission.control.activation import build_activation
from short_alpha_admission.control.allocation import allocation_ledger, resolve_base_allocations
from short_alpha_admission.artifacts.store import artifact_hashes, git_state, prepare_run, publish_run, sha256_file, source_tree_hash, write_json
from short_alpha_admission.config.card_loader import load_card, validate_card_against_runtime
from short_alpha_admission.config.runtime import ExecutionScenario, RunConfig, load_config
from short_alpha_admission.data.catalog import snapshot_json, snapshot_sources, verify_all_publish_time_assumptions
from short_alpha_admission.review.decision import decision_table
from short_alpha_admission.execution.simulator import ExecutionConfig, apply_execution
from short_alpha_admission.integrations.analysis_v2_bridge import optional_calculate_metrics, optional_contract_info
from short_alpha_admission.market_data import DataRequest, local_provider_from_config
from short_alpha_admission.market_data.contracts import canonical_dataset_id
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission.data.pit import validate_known_at
from short_alpha_admission.infrastructure.paths import canonical_output_root, extension_resource, resolve_output_root
from short_alpha_admission.plugins.registry import StrategySpec, resolve_registry
from short_alpha_admission.plugins.discovery import PluginCompatibilityError
from short_alpha_admission.plugins.coordination import coordinate_signals
from short_alpha_admission.review.core import add_evidence_status, strategy_board_extended
from short_alpha_admission.review.combination import combination_board
from short_alpha_admission.review.execution_quality import capacity_board, execution_board
from short_alpha_admission.review.overlap import overlap_risk_board
from short_alpha_admission.review.periods import period_board, yearly_board
from short_alpha_admission.review.style import style_attribution
from short_alpha_admission.review.gate import activation_gate_board
from short_alpha_admission.review.artifact_names import review_artifact_filename
from short_alpha_admission.contracts.signals import validate_signals
from short_alpha_admission.contracts.status import (
    PreflightStatus,
    ReviewDecision,
    RunStatus,
    derive_overall_status,
    review_decision_from_admission,
    validate_stage_state,
)
from short_alpha_admission.review.trial_census import produce_trial_census_report
from short_alpha_admission.contracts.runtime import build_runtime_spec, validate_runtime_spec
from short_alpha_admission.execution.risk import validate_risk_budget, write_risk_budget_violations
from short_alpha_admission.workflows.preflight import (
    PreflightIssue,
    PreflightReport,
    evaluate_preflight,
    execute_screening,
)


def _enrich_prices(provider: MarketDataProvider, signals: pd.DataFrame, start: str, end: str | None) -> pd.DataFrame:
    codes = signals["stock_code"].drop_duplicates().tolist()
    request = DataRequest.build(start=start, end=end, stock_codes=codes)
    prices = provider.read("stock_daily", request)
    if prices.empty:
        raise RuntimeError("no price data for generated signals")
    limits = provider.read("stk_limit", request)
    if limits.empty:
        raise RuntimeError("stk_limit is required by the shared execution layer")
    prices = prices.merge(
        limits[["stock_code", "trade_date", "up_limit", "down_limit"]],
        on=["stock_code", "trade_date"], how="left", validate="one_to_one",
    )
    # Use PIT ST flags when available; fall back to static ST snapshot
    try:
        st_pit = provider.read("st_flags_pit", DataRequest.build(start=start, end=end, stock_codes=codes))
        if not st_pit.empty and "is_st_pit" in st_pit.columns:
            prices = prices.merge(
                st_pit[["stock_code", "trade_date", "is_st_pit"]],
                on=["stock_code", "trade_date"], how="left", validate="one_to_one"
            )
            prices["is_st_static"] = prices["is_st_pit"].fillna(False)
            prices = prices.drop(columns=["is_st_pit"], errors="ignore")
        else:
            raise ValueError("empty st_flags_pit, falling back to static")
    except Exception:
        basics = provider.read("stock_basic", DataRequest.build(stock_codes=codes))
        prices = prices.merge(basics[["stock_code", "is_st_static"]], on="stock_code", how="left", validate="many_to_one")
    prices["volume"] = prices["volume_shares"]
    if prices.duplicated(["stock_code", "trade_date"]).any():
        raise ValueError("shared price panel has duplicate primary keys")
    return prices


def _calendar(provider: MarketDataProvider, start: str, end: str | None, benchmark_id: str = "csi1000") -> tuple[pd.DataFrame, pd.DataFrame]:
    if benchmark_id != "csi1000":
        raise RuntimeError(f"unsupported benchmark for local provider: {benchmark_id}")
    request = DataRequest.build(start=start, end=end)
    benchmark = provider.read("benchmark_csi1000", request)
    if benchmark.empty:
        raise RuntimeError(f"{benchmark_id} benchmark is required by the shared runner")
    benchmark["trade_date"] = pd.to_datetime(benchmark["trade_date"])
    trade_calendar = provider.read("trade_calendar", request)
    calendar = trade_calendar[trade_calendar["is_open"].astype(int).eq(1)][["trade_date"]].drop_duplicates()
    calendar = calendar.merge(benchmark[["trade_date", "daily_return"]], on="trade_date", how="left", validate="one_to_one")
    calendar["daily_return"] = calendar["daily_return"].fillna(0.0)
    return calendar[["trade_date"]], calendar[["trade_date", "daily_return"]]


def _weights(specs: list[StrategySpec], text: str | None) -> dict[str, float]:
    if text:
        values = {}
        for item in text.split(","):
            sid, value = item.split("=", 1)
            values[sid.strip()] = float(value)
        if set(values) != {spec.strategy_id for spec in specs}:
            raise ValueError("portfolio weights must name exactly the selected strategies")
    else:
        # Concrete strategy IDs belong to the extension project.  This
        # fallback is only for an ad-hoc run without a profile, so distribute
        # capital evenly across the selected registry entries.
        share = 1.0 / len(specs) if specs else 0.0
        values = {spec.strategy_id: share for spec in specs}
    if any(value <= 0 for value in values.values()) or sum(values.values()) > 1.000001:
        raise ValueError("portfolio weights must be positive and sum to at most one")
    return values


def _legacy_diff(root: Path, strategy_dir: Path, signals: pd.DataFrame, strategy_id: str) -> None:
    legacy_path = canonical_output_root(root) / "runs" / "legacy_baseline_20260712" / "signal_board.parquet"
    if not legacy_path.exists():
        return
    legacy = pd.read_parquet(legacy_path, columns=["strategy_id", "trade_date", "stock_code"])
    legacy = legacy[legacy.strategy_id.eq(strategy_id)].rename(columns={"trade_date": "signal_date"})
    current = signals[["signal_date", "stock_code"]]
    diff = legacy.merge(current, on=["signal_date", "stock_code"], how="outer", indicator=True)
    diff["match_status"] = diff["_merge"].map({"both": "BOTH", "left_only": "LEGACY_ONLY", "right_only": "V2_ONLY"})
    diff.drop(columns="_merge").to_csv(strategy_dir / "migration_diff.csv", index=False)
    write_json(strategy_dir / "migration_diff_summary.json", {
        "strategy_id": strategy_id, "legacy_rows": int(len(legacy)), "current_rows": int(len(current)),
        "row_diff_counts": {str(k): int(v) for k, v in diff.match_status.value_counts().items()},
    })


def _scale_sleeve(daily: pd.DataFrame, holdings: pd.DataFrame, allocation: float) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Convert standalone holdings to portfolio weights.

    Daily PnL remains a standalone sleeve result. Currency notionals already use
    the sleeve capital base and must not be multiplied a second time.
    """
    h = holdings.copy()
    for column in ("weight", "gross_contribution", "entry_cost", "exit_cost", "net_contribution"):
        if column in h:
            h[column] = h[column] * allocation
    h["portfolio_weight"] = allocation
    return daily.copy(), h


def _prepare_signals(signals: pd.DataFrame, spec: StrategySpec, run_id: str,
                     scenario: ExecutionScenario, allocation: float) -> pd.DataFrame:
    out = signals.copy()
    out["run_id"] = run_id
    out["schema_version"] = "signal_board/1.1"
    out["entry_model"] = scenario.entry_model
    out["portfolio_weight"] = allocation
    return out


def _scenario_run(root: Path, spec: StrategySpec, signals: pd.DataFrame, prices: pd.DataFrame,
                  calendar: pd.DataFrame, benchmark: pd.DataFrame, scenario: ExecutionScenario,
                  allocation: float, config: RunConfig,
                  card_stop_loss_pct: float = 0.0,
                  card_trailing_stop_pct: float = 0.0) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    candidate = _prepare_signals(signals, spec, config.run_id, scenario, allocation)
    validate_signals(candidate)
    sleeve_capital = config.capital_base_cny if config.sleeve_mode == "standalone" else config.capital_base_cny * allocation
    # Card-level stop_loss/trailing_stop take precedence over scenario-level defaults
    effective_stop_loss = card_stop_loss_pct if card_stop_loss_pct > 0 else scenario.stop_loss_pct
    effective_trailing_stop = card_trailing_stop_pct if card_trailing_stop_pct > 0 else scenario.trailing_stop_pct
    executions = apply_execution(candidate, prices, ExecutionConfig(
        one_way_cost=scenario.one_way_cost, capital_base_cny=sleeve_capital,
        min_amount_cny=scenario.min_amount_cny, max_open_gap=scenario.max_open_gap,
        participation_rate=scenario.participation_rate, entry_model=scenario.entry_model,
        block_static_st=config.block_st, block_entry_suspended=config.block_suspended,
        block_entry_limit_locked=config.block_limit_locked,
        block_b_share=config.block_b_share,
        block_star_board=config.block_star_board, scenario_id=scenario.scenario_id,
        stop_loss_pct=effective_stop_loss,
        trailing_stop_pct=effective_trailing_stop,
    ))
    daily, holdings = daily_pnl(
        executions, prices, cost=None, max_exit_delay=config.max_exit_delay,
        block_exit_limit_down=config.block_limit_locked,
        block_exit_suspended=config.block_suspended,
    )
    if daily.empty:
        raise RuntimeError(f"{spec.strategy_id}/{spec.version} has no held tranches")
    daily = calendarize_daily(daily, calendar, benchmark)
    _, holdings = _scale_sleeve(daily, holdings, allocation)
    return executions, daily, holdings


def _publish_blocked_run(
    *,
    root: Path,
    project_root: Path,
    config: RunConfig,
    config_sha256: str,
    specs: list[StrategySpec],
    provider: MarketDataProvider,
    report: PreflightReport,
    snapshots: list[Any],
    staging: Path,
    final: Path,
) -> Path:
    """Publish a diagnostic preflight receipt without entering the Run stage."""
    write_json(staging / "preflight_report.json", report.to_dict())
    try:
        provider_snapshot = provider.snapshot()
    except Exception as exc:  # diagnostics must not hide the blocking reason
        provider_snapshot = {"status": "UNAVAILABLE", "error": str(exc), "reads": []}
    write_json(staging / "data_snapshot.json", provider_snapshot)
    errors = [item.code for item in report.blocking_reasons]
    validate_stage_state(
        PreflightStatus.BLOCKED.value, None, None, allow_in_progress=False,
    )
    manifest = {
        "schema_version": "admission_manifest/1.1",
        "run_id": config.run_id,
        "mode": config.mode,
        "status": "BLOCKED",
        "start": config.start,
        "end": config.end,
        "strategies": [],
        "strategy_ids": list(report.strategy_ids),
        "primary_scenario": config.primary_scenario,
        "periods": config.periods.__dict__,
        "benchmark_id": config.benchmark_id,
        "resolved_config": {
            "schema_version": config.schema_version,
            "run_id": config.run_id,
            "config_sha256": config_sha256,
        },
        "market_data": {
            "provider_id": getattr(provider, "provider_id", "unknown"),
            "api_version": getattr(provider, "api_version", "unknown"),
            "snapshot_sha256": provider_snapshot.get("snapshot_sha256"),
        },
        "data_declared_snapshot": snapshot_json(snapshots),
        "plugins": {
            "strategy_catalog": [
                {
                    "distribution": spec.plugin_distribution,
                    "version": spec.plugin_version,
                    "api_version": spec.plugin_api_version,
                    "source_hash": spec.plugin_source_hash,
                }
                for spec in specs
            ],
        },
        "runtime_source_sha256": source_tree_hash(project_root / "src"),
        "preflight_status": PreflightStatus.BLOCKED.value,
        "run_status": None,
        "review_decision": None,
        "overall_status": PreflightStatus.BLOCKED.value,
        "preflight_report": "preflight_report.json",
        "git": git_state(root),
        "errors": errors,
    }
    write_json(staging / "manifest.json", manifest)
    write_json(staging / "run_status.json", {
        "schema_version": "run_status/1.1",
        "run_id": config.run_id,
        "status": "BLOCKED",
        "errors": errors,
        "preflight_status": PreflightStatus.BLOCKED.value,
        "run_status": None,
        "review_decision": None,
        "overall_status": PreflightStatus.BLOCKED.value,
    })
    publish_run(staging, final)
    manifest["artifacts"] = artifact_hashes(final)
    write_json(final / "manifest.json", manifest)
    return final


def _default_config(root: Path, project_root: Path, output_root: Path, run_id: str, start: str, end: str | None,
                    strategy_ids: list[str], weights_text: str | None, cost: float,
                    capital_base_cny: float, min_amount_cny: float, max_open_gap: float,
                    participation_rate: float) -> RunConfig:
    values: dict[str, float] = {}
    if weights_text:
        for item in weights_text.split(","):
            sid, value = item.split("=", 1)
            values[sid.strip()] = float(value)
    else:
        selected = list(strategy_ids or [])
        share = 1.0 / len(selected) if selected else 0.0
        values = {sid: share for sid in selected}
    allocations = tuple({"strategy_id": sid, "allocation": values.get(sid, 0.0), "version": None} for sid in strategy_ids)
    raw = {
        "schema_version": "admission_config/1.1", "mode": "admission",
        "run": {"run_id": run_id, "start": start, "end": end},
        "strategies": allocations,
        "evaluation": {"benchmark": "csi1000", "sleeve_mode": "portfolio"},
        "execution": {"scenarios": ["next_open", "next_vwap", "next_close"],
                       "one_way_costs": [cost], "participation_rate": participation_rate,
                       "min_amount_cny": min_amount_cny, "max_open_gap": max_open_gap,
                       "primary_scenario": f"next_vwap_{int(cost * 10000)}bp_{format(participation_rate * 100, 'g').replace('.', 'p')}pct"},
        "periods": {"research": ["2021-01-01", "2023-12-31"], "validation": ["2024-01-01", "2024-12-31"], "lockbox": ["2025-01-01", "2026-12-31"]},
        "portfolio": {"capital_base_cny": capital_base_cny},
        "outputs": {"root": str(output_root), "fingerprint_inputs": True},
        "data": {"root": str(root)},
    }
    temp = project_root / ".runtime_config.tmp.yaml"
    import yaml
    temp.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    try:
        return load_config(temp)
    finally:
        temp.unlink(missing_ok=True)


def _apply_multiplicative_overlays(
    core_signals: dict[str, pd.DataFrame],
    overlay_signals: dict[str, pd.DataFrame],
    overlay_targets: dict[str, tuple[str, ...]],
) -> dict[str, pd.DataFrame]:
    """Return a transactionally updated core-signal mapping.

    An overlay must explicitly name its targets.  Its boost redistributes only
    within each target's original daily gross weight, so it cannot silently
    apply to unrelated sleeves or consume cash.
    """
    result = {strategy_id: frame.copy() for strategy_id, frame in core_signals.items()}
    for overlay_id, overlay_sig in overlay_signals.items():
        targets = overlay_targets.get(overlay_id, ())
        if not targets:
            raise ValueError(f"multiplicative overlay {overlay_id} has no explicit overlay_targets")
        unknown = sorted(set(targets) - set(result))
        if unknown:
            raise ValueError(f"multiplicative overlay {overlay_id} targets missing core strategies: {unknown}")
        boost_col = overlay_sig[["signal_date", "stock_code", "boost_factor"]].dropna()
        if boost_col.empty:
            continue
        for core_id in targets:
            core = result[core_id].copy()
            original_total = core.groupby("signal_date")["target_weight"].transform("sum")
            merged = core.merge(boost_col, on=["signal_date", "stock_code"], how="left", suffixes=("", "_overlay"))
            boost = merged["boost_factor"].fillna(1.0)
            merged["target_weight"] = merged["target_weight"] * boost
            merged.drop(columns=["boost_factor"], inplace=True, errors="ignore")
            date_totals = merged.groupby("signal_date")["target_weight"].transform("sum").replace(0, 1.0)
            merged["target_weight"] = merged["target_weight"] / date_totals * original_total
            result[core_id] = merged
    return result


def _is_multiplicative(card) -> bool:
    """Return True if the card's overlay_semantics is multiplicative."""
    sd = card.raw.get("signal_definition", {})
    return str(sd.get("overlay_semantics", "additive")) == "multiplicative"


def _run_scenarios_for_core(
    spec: StrategySpec,
    card,
    raw_signals: pd.DataFrame,
    observations: pd.DataFrame,
    prices: pd.DataFrame,
    prices_for_style: pd.DataFrame,
    staging: Path,
    provider: MarketDataProvider,
    config: RunConfig,
    calendar: pd.DataFrame,
    benchmark: pd.DataFrame,
    allocations: dict[str, float],
    root: Path,
    scenario_list: list,
    daily_frames: list,
    holdings_frames: list,
    primary_holdings_frames: list,
    execution_frames: list,
) -> None:
    """Run execution scenarios for a single core strategy and persist results."""
    strategy_dir = staging / "strategies" / spec.strategy_id
    allocation = allocations.get(spec.strategy_id, 0.0)

    pit_rejections = validate_known_at(raw_signals)
    pit_rejections.to_parquet(strategy_dir / "signal_rejections.parquet", index=False)
    if not pit_rejections.empty:
        raise RuntimeError(f"PIT validation rejected {len(pit_rejections)} signal rows")

    for scenario in scenario_list:
        if scenario.entry_model not in card.allowed_entry_models:
            raise ValueError(
                f"scenario entry_model {scenario.entry_model!r} is not allowed by card "
                f"{card.strategy_id}: {sorted(card.allowed_entry_models)}"
                )
        card_exec = card.raw.get("execution", {})
        card_stop_loss_pct = float(card_exec.get("stop_loss_pct", 0.0))
        card_trailing_stop_pct = float(card_exec.get("trailing_stop_pct", 0.0))
        executions, daily, holdings = _scenario_run(
                root, spec, raw_signals, prices, calendar, benchmark, scenario, allocation, config,
                card_stop_loss_pct=card_stop_loss_pct,
                card_trailing_stop_pct=card_trailing_stop_pct,
            )
        scenario_dir = strategy_dir / "scenarios" / scenario.scenario_id
        scenario_dir.mkdir(parents=True, exist_ok=True)
        prepared = _prepare_signals(raw_signals, spec, config.run_id, scenario, allocation)
        prepared.to_parquet(scenario_dir / "signal_board.parquet", index=False)
        executions.to_parquet(scenario_dir / "execution_board.parquet", index=False)
        holdings.to_parquet(scenario_dir / "holdings.parquet", index=False)
        daily.to_parquet(scenario_dir / "daily_strategy_pnl.parquet", index=False)
        if scenario.scenario_id == config.primary_scenario:
            observations.to_parquet(strategy_dir / "signal_observations.parquet", index=False)
            _legacy_diff(root, strategy_dir, prepared, spec.strategy_id)
        daily_frames.append(daily)
        holdings_frames.append(holdings)
        execution_frames.append(executions)
        if scenario.scenario_id == config.primary_scenario:
            primary_holdings_frames.append(holdings)
    # Price frame for style attribution
    if prices_for_style is not None:
        pass  # caller collects prices_for_style via price_frames


def _setup_issue(exc: Exception) -> PreflightIssue:
    if isinstance(exc, PluginCompatibilityError):
        code = "PLUGIN_API_INCOMPATIBLE"
    elif isinstance(exc, FileNotFoundError):
        code = "RESOURCE_MISSING"
    elif isinstance(exc, KeyError):
        code = "STRATEGY_NOT_REGISTERED"
    elif isinstance(exc, (ValueError, TypeError)):
        code = "CONFIG_INVALID"
    else:
        code = "PLUGIN_LOAD_FAILED"
    return PreflightIssue(code=code, message=f"{type(exc).__name__}: {exc}")


def _publish_setup_blocked(
    *,
    staging: Path,
    final: Path,
    run_id: str,
    start: str | None,
    end: str | None,
    exc: Exception,
) -> Path:
    """Publish a minimal Preflight receipt when setup cannot be resolved."""
    issue = _setup_issue(exc)
    report = PreflightReport(
        request_id=run_id,
        strategy_ids=(),
        checked_at=datetime.now(timezone.utc).isoformat(),
        checks={"setup": "BLOCK"},
        warnings=(),
        blocking_reasons=(issue,),
        preflight_status=PreflightStatus.BLOCKED.value,
    )
    write_json(staging / "preflight_report.json", report.to_dict())
    manifest = {
        "schema_version": "admission_manifest/1.1",
        "run_id": run_id,
        "start": start,
        "end": end,
        "preflight_status": PreflightStatus.BLOCKED.value,
        "run_status": None,
        "review_decision": None,
        "overall_status": PreflightStatus.BLOCKED.value,
        "preflight_report": "preflight_report.json",
        "errors": [issue.code, issue.message],
    }
    write_json(staging / "manifest.json", manifest)
    write_json(staging / "run_status.json", {
        "schema_version": "run_status/1.1",
        "run_id": run_id,
        "status": "BLOCKED",
        "errors": [issue.message],
        "preflight_status": PreflightStatus.BLOCKED.value,
        "run_status": None,
        "review_decision": None,
        "overall_status": PreflightStatus.BLOCKED.value,
    })
    publish_run(staging, final)
    manifest["artifacts"] = artifact_hashes(final)
    write_json(final / "manifest.json", manifest)
    return final


def _run_plan(
    *,
    config: RunConfig,
    config_sha256: str,
    specs: list[StrategySpec],
    cards: list[Any],
    snapshots: list[Any],
    provider: MarketDataProvider,
    scenario_list: list[ExecutionScenario],
    project_root: Path,
    screening: dict[str, Any],
) -> dict[str, Any]:
    """Freeze every mutable input before the formal Run starts."""
    return {
        "schema_version": "run_plan/1.0",
        "run_id": config.run_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "strategy_roster": [
            {
                "strategy_id": spec.strategy_id,
                "strategy_version": spec.version,
                "plugin_distribution": spec.plugin_distribution,
                "plugin_version": spec.plugin_version,
                "plugin_api_version": spec.plugin_api_version,
                "plugin_source_hash": spec.plugin_source_hash,
                "plugin_entry_point": spec.plugin_entry_point,
                "card_sha256": card.sha256,
            }
            for spec, card in zip(specs, cards)
        ],
        "data_source_plugin": dict(getattr(provider, "plugin_metadata", {})),
        "provider": {
            "provider_id": provider.provider_id,
            "api_version": provider.api_version,
        },
        "data_snapshot": snapshot_json(snapshots),
        "screening": screening,
        "resolved_config": {
            "schema_version": config.schema_version,
            "sha256": config_sha256,
            "start": config.start,
            "end": config.end,
            "allocations": [item.__dict__ for item in config.allocations],
        },
        "periods": config.periods.__dict__,
        "execution_scenarios": [item.__dict__ for item in scenario_list],
        "primary_scenario": config.primary_scenario,
        "expected_artifacts": [
            "manifest.json", "run_status.json", "data_snapshot.json",
            "strategy_board.csv", "decision_table.csv",
        ],
        "source_revision": git_state(project_root),
    }


def run_registered(
    root: Path, project_root: Path, strategy_ids: list[str] | None, start: str | None, end: str | None,
    output_root: Path, run_id: str, weights_text: str | None = None, cost: float | None = None,
    capital_base_cny: float | None = None, min_amount_cny: float | None = None,
    max_open_gap: float | None = None, participation_rate: float | None = None,
    config_path: Path | None = None, all_scenarios: bool = False,
) -> Path:
    output_root = resolve_output_root(project_root, output_root, kind="runs")
    staging, final = prepare_run(output_root, run_id)
    try:
        if config_path is None:
            roster_path = extension_resource(project_root, "config", "paper_roster_v1.yaml")
            config_path = roster_path if roster_path.exists() else None
        config = load_config(
            config_path, run_id=run_id, start=start, end=end, output_root=output_root,
            weights_text=weights_text, cost=cost, capital_base_cny=capital_base_cny,
            min_amount_cny=min_amount_cny, max_open_gap=max_open_gap,
            participation_rate=participation_rate,
        ) if config_path else _default_config(
            root, project_root, output_root, run_id, start or "2021-01-01", end,
            strategy_ids or [], weights_text,
            cost if cost is not None else 0.0015,
            capital_base_cny if capital_base_cny is not None else 10_000_000.0,
            min_amount_cny if min_amount_cny is not None else 20_000_000.0,
            max_open_gap if max_open_gap is not None else 0.07,
            participation_rate if participation_rate is not None else 0.02,
        )
        config_source_hash = sha256_file(config_path) if config_path and config_path.exists() else ""
        config_sha256 = hashlib.sha256(json.dumps({
            "source_hash": config_source_hash,
            "resolved": config.__dict__,
        }, sort_keys=True, default=str).encode()).hexdigest()
        strategy_ids = strategy_ids or [item.strategy_id for item in config.allocations if item.is_runnable]
        if not strategy_ids:
            raise ValueError("no ACTIVE or SHADOW strategies are configured")
        specs = resolve_registry(project_root, strategy_ids)
        cards = [load_card(spec.card_path) for spec in specs]
        run_states = {item.strategy_id: item.run_state for item in config.allocations if item.enabled}
        family_ids = {item.strategy_id: item.family_id or "unclassified" for item in config.allocations}
        base_allocation = resolve_base_allocations(config, specs, cards)
        allocations = {sid: item.base_weight for sid, item in base_allocation.items()}
        for spec, card in zip(specs, cards):
            is_multiplicative = _is_multiplicative(card)
            allocation = allocations.get(spec.strategy_id, 0.0)
            state = run_states.get(spec.strategy_id, "ACTIVE")
            if config.sleeve_mode == "portfolio" and state == "ACTIVE" and allocation <= 0 and not is_multiplicative:
                raise ValueError(
                    f"selected strategy has no positive portfolio allocation: {spec.strategy_id}"
                )
            validate_card_against_runtime(
                card,
                strategy_id=spec.strategy_id, version=spec.version,
                hold_days=spec.hold_days, entry_model=spec.entry_model,
                role=spec.role,
                allocation=allocation if (
                    config.sleeve_mode == "portfolio" and state == "ACTIVE" and not is_multiplicative
                ) else None,
            )
        provider = local_provider_from_config(root, project_root, config.data)
    except Exception as exc:
        return _publish_setup_blocked(
            staging=staging, final=final, run_id=run_id, start=start, end=end, exc=exc,
        )

    # Admission treats regime as an observation. Applying a policy here would
    # make the gate an unreviewed timing strategy during selection.
    daily_activation = pd.DataFrame()
    errors: list[str] = []
    preflight_status = PreflightStatus.READY.value
    # ── Phase 1 containers ──
    overlay_signals: dict[str, pd.DataFrame] = {}
    core_signals: dict[str, pd.DataFrame] = {}
    core_observations: dict[str, pd.DataFrame] = {}
    core_prices: dict[str, pd.DataFrame] = {}
    core_cards: dict[str, object] = {}
    daily_frames: list[pd.DataFrame] = []
    standalone_daily_frames: list[pd.DataFrame] = []
    holdings_frames: list[pd.DataFrame] = []
    standalone_holdings_frames: list[pd.DataFrame] = []
    primary_holdings_frames: list[pd.DataFrame] = []
    execution_frames: list[pd.DataFrame] = []
    standalone_execution_frames: list[pd.DataFrame] = []
    price_frames: list[pd.DataFrame] = []
    strategy_rows: list[dict[str, Any]] = []
    preflight_report: PreflightReport | None = None
    scenario_list = list(config.scenarios) if all_scenarios else [config.primary]
    try:
        snapshots = snapshot_sources(root, cards, config.start, config.end, provider=provider)
        write_json(staging / "data_declared_snapshot.json", snapshot_json(snapshots))
        pd.DataFrame([{
            "logical_name": item.logical_name, "status": item.status, "date_min": item.date_min,
            "date_max": item.date_max, "file_count": item.file_count, "byte_count": item.byte_count,
            "issues": ";".join(item.issues), "fingerprint": item.fingerprint,
        } for item in snapshots]).to_csv(staging / "data_declared_health_board.csv", index=False)
        snapshot_by_name = {item.logical_name: item for item in snapshots}
        pit_assumptions = verify_all_publish_time_assumptions(snapshots)
        if pit_assumptions:
            write_json(staging / "pit_publish_time_assumptions.json", pit_assumptions)
            pd.DataFrame.from_dict(pit_assumptions, orient="index").to_csv(
                staging / "pit_publish_time_assumptions.csv"
            )

        # ── Apply PIT verification results to snapshot status ──────
        # For sources where publish_time_assumption was verified (fetch
        # timestamp confirms after-market-close publication), remove the
        # "source_publish_time_assumed" issue from the snapshot so the
        # admission board reflects the improved known_at confidence.
        if pit_assumptions:
            for logical_name, result in pit_assumptions.items():
                if result.get("verified") and logical_name in snapshot_by_name:
                    snap = snapshot_by_name[logical_name]
                    old_issues = list(snap.issues)
                    new_issues = [i for i in old_issues if i != "source_publish_time_assumed"]
                    if len(new_issues) != len(old_issues):
                        snap.issues = tuple(new_issues)
                        snap.status = "PASS" if not new_issues else "WARN"

        # Some providers expose a publication receipt only after the first
        # read. Refresh that evidence before the preflight gate so a source
        # cannot become BLOCKED after the Run stage has already started.
        if pit_assumptions is not None and hasattr(provider, "published_at"):
            _updated = False
            for snap in snapshot_by_name.values():
                if snap.actual_fetch_ts is not None:
                    continue
                try:
                    ts = provider.published_at(snap.logical_name)
                except Exception:
                    ts = None
                if ts is not None:
                    snap.actual_fetch_ts = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")
                    _updated = True
            if _updated:
                post_pit = verify_all_publish_time_assumptions(list(snapshot_by_name.values()))
                if post_pit:
                    pit_assumptions.update(post_pit)
                    write_json(staging / "pit_publish_time_assumptions.json", pit_assumptions)
                    pd.DataFrame.from_dict(pit_assumptions, orient="index").to_csv(
                        staging / "pit_publish_time_assumptions.csv",
                    )
                    for logical_name, result in post_pit.items():
                        if result.get("verified") and logical_name in snapshot_by_name:
                            snap = snapshot_by_name[logical_name]
                            old_issues = list(snap.issues)
                            new_issues = [i for i in old_issues if i != "source_publish_time_assumed"]
                            if len(new_issues) != len(old_issues):
                                snap.issues = tuple(new_issues)
                                snap.status = "PASS" if not new_issues else "WARN"

        # ── Stage 1: Preflight gate ─────────────────────────────────
        # Nothing below this point is allowed to build signals or simulate
        # fills until the cheap deterministic checks have passed.
        screening_settings = config.extra.get("preflight", {}).get("screening")
        screening = execute_screening(
            root=root,
            specs=specs,
            provider=provider,
            settings=screening_settings if isinstance(screening_settings, dict) else None,
        )
        write_json(staging / "screening_report.json", screening)
        preflight_report = evaluate_preflight(
            request_id=config.run_id,
            strategy_ids=strategy_ids,
            specs=specs,
            cards=cards,
            config=config,
            snapshots=snapshots,
            provider=provider,
            screening=screening,
            checked_at=datetime.now(timezone.utc).isoformat(),
        )
        preflight_status = preflight_report.preflight_status
        write_json(staging / "preflight_report.json", preflight_report.to_dict())
        if not preflight_report.ready:
            return _publish_blocked_run(
                root=root,
                project_root=project_root,
                config=config,
                config_sha256=config_sha256,
                specs=specs,
                provider=provider,
                report=preflight_report,
                snapshots=snapshots,
                staging=staging,
                final=final,
            )

        write_json(staging / "run_plan.json", _run_plan(
            config=config,
            config_sha256=config_sha256,
            specs=specs,
            cards=cards,
            snapshots=snapshots,
            provider=provider,
            scenario_list=scenario_list,
            project_root=project_root,
            screening=screening,
        ))
        # These reads belong to Run and happen only after the immutable plan is
        # written and Preflight has returned READY.
        calendar, benchmark = _calendar(provider, config.start, config.end, config.benchmark_id)

        # ── Build RuntimeSpec for each strategy ──
        runtime_specs = {}
        for spec, card in zip(specs, cards):
            try:
                rs = build_runtime_spec(
                    card,
                    config_allocation=allocations.get(spec.strategy_id, 0.0),
                    registry_default_weight=getattr(spec, "default_weight", 0.0),
                    sleeve_mode=(config.sleeve_mode if run_states.get(spec.strategy_id) == "ACTIVE" else "standalone"),
                )
                validate_runtime_spec(rs, sleeve_mode=(config.sleeve_mode if run_states.get(spec.strategy_id) == "ACTIVE" else "standalone"))
                runtime_specs[spec.strategy_id] = {
                    "strategy_id": rs.strategy_id,
                    "strategy_version": rs.strategy_version,
                    "card_sha256": rs.card_sha256,
                    "allocation": rs.allocation,
                    "role": rs.role,
                    "hold_days": rs.hold_days,
                    "entry_model": rs.entry_model,
                    "allowed_entry_models": list(rs.allowed_entry_models),
                    "max_portfolio_weight": rs.max_portfolio_weight,
                    "max_single_name_weight": rs.max_single_name_weight,
                    "max_industry_weight": rs.max_industry_weight,
                    "risk_budget_hash": rs.risk_budget_hash,
                    "run_state": run_states.get(spec.strategy_id, "ACTIVE"),
                    "family_id": family_ids.get(spec.strategy_id, "unclassified"),
                }
            except ValueError as e:
                errors.append(f"{spec.strategy_id} RuntimeSpec: {e}")
                strategy_rows.append({"strategy_id": spec.strategy_id, "engineering_status": "FAILED",
                                      "data_status": "UNKNOWN", "data_issues": f"runtime_spec_conflict:{e}"})
        write_json(staging / "runtime_specs.json", {
            "schema_version": "runtime_specs/1.0",
            "specs": runtime_specs,
        })

        # ═══════════════════════════════════════════════════════════════
        # Phase 1: Build all signals (core + overlay)
        # ═══════════════════════════════════════════════════════════════
        for spec, card in zip(specs, cards):
            strategy_dir = staging / "strategies" / spec.strategy_id
            strategy_dir.mkdir(parents=True, exist_ok=True)
            try:
                source_items = [snapshot_by_name.get(str(item.get("logical_name"))) for item in card.data_sources]
                source_items = [item for item in source_items if item is not None]
                if any(item.status == "BLOCK" for item in source_items):
                    strategy_rows.append({
                        "strategy_id": spec.strategy_id, "strategy_version": spec.version,
                        "card_sha256": card.sha256, "allocation": allocations.get(spec.strategy_id, 0.0),
                        "run_state": run_states.get(spec.strategy_id, "ACTIVE"),
                        "family_id": family_ids.get(spec.strategy_id, "unclassified"),
                        "engineering_status": "DATA_BLOCKED", "data_status": "BLOCK",
                        "data_issues": ";".join(sorted({issue for item in source_items for issue in item.issues})),
                        "trial_census_status": str(card.raw.get("evidence", {}).get("trial_census_status", "missing")),
                    })
                    continue
                # Build regime_map from daily_activation if available (方向二)
                builder_kwargs = {}
                if not daily_activation.empty:
                    strategy_regime = daily_activation[daily_activation.strategy_id == spec.strategy_id]
                    if not strategy_regime.empty:
                        regime_map = dict(zip(
                            [str(d.date()) for d in strategy_regime.trade_date],
                            strategy_regime.regime_status,
                        ))
                        builder_kwargs["regime_map"] = regime_map
                if spec.uses_market_data_provider:
                    raw_signals, observations = spec.builder(
                        root, config.start, config.end, data_provider=provider, **builder_kwargs,
                    )
                else:
                    raw_signals, observations = spec.builder(root, config.start, config.end)
                if raw_signals.empty:
                    # An empty signal set is a legitimate daily outcome for a
                    # sparse/event strategy.  Keep it distinct from a broken
                    # builder so the routine runner can still publish PARTIAL.
                    source_items = [snapshot_by_name.get(str(item.get("logical_name"))) for item in card.data_sources]
                    source_items = [item for item in source_items if item is not None]
                    data_status = (
                        "BLOCK" if any(item.status == "BLOCK" for item in source_items)
                        else "WARN" if any(item.status == "WARN" for item in source_items)
                        else "PASS"
                    )
                    strategy_rows.append({
                        "strategy_id": spec.strategy_id,
                        "strategy_version": spec.version,
                        "card_sha256": card.sha256,
                        "allocation": allocations.get(spec.strategy_id, 0.0),
                        "run_state": run_states.get(spec.strategy_id, "ACTIVE"),
                        "family_id": family_ids.get(spec.strategy_id, "unclassified"),
                        "engineering_status": "NO_SIGNAL",
                        "data_status": data_status,
                        "data_issues": ";".join(sorted({issue for item in source_items for issue in item.issues})),
                        "trial_census_status": str(card.raw.get("evidence", {}).get("trial_census_status", "missing")),
                        "signal_count": 0,
                    })
                    continue
                if raw_signals.strategy_id.nunique() != 1 or raw_signals.strategy_id.iloc[0] != spec.strategy_id:
                    raise ValueError("builder returned unexpected strategy id")
                if raw_signals.strategy_version.nunique() != 1 or raw_signals.strategy_version.iloc[0] != spec.version:
                    raise ValueError("builder returned unexpected strategy version")
                source_items = [snapshot_by_name.get(str(item.get("logical_name"))) for item in card.data_sources]
                source_items = [item for item in source_items if item is not None]
                # The data-catalog fingerprints already identify every source
                # file used by this strategy.  Do not build a full provider
                # snapshot (including large coverage sets) once per strategy;
                # the complete snapshot is recorded once in the final
                # manifest below.
                source_fingerprint = (
                    __import__("hashlib").sha256(
                        "|".join(sorted(item.fingerprint for item in source_items)).encode()
                    ).hexdigest() if source_items else "unknown"
                )
                raw_signals = raw_signals.copy()
                raw_signals["source_fingerprint"] = source_fingerprint

                # ── Route: multiplicative overlay → overlay_signals ──
                if _is_multiplicative(card):
                    overlay_signals[spec.strategy_id] = raw_signals
                    observations.to_parquet(strategy_dir / "signal_observations.parquet", index=False)
                    raw_signals.to_parquet(strategy_dir / "signal_board.parquet", index=False)
                    trial_status = str(card.raw.get("evidence", {}).get("trial_census_status", "missing"))
                    data_status = ("BLOCK" if any(item.status == "BLOCK" for item in source_items)
                                   else "WARN" if any(item.status == "WARN" for item in source_items) else "PASS")
                    data_issues = ";".join(sorted({issue for item in source_items for issue in item.issues}))
                    strategy_rows.append({
                        "strategy_id": spec.strategy_id, "strategy_version": spec.version,
                        "card_sha256": card.sha256, "allocation": allocations.get(spec.strategy_id, 0.0),
                        "run_state": run_states.get(spec.strategy_id, "ACTIVE"),
                        "family_id": family_ids.get(spec.strategy_id, "unclassified"),
                        "engineering_status": "OVERLAY_SKIPPED", "data_status": data_status,
                        "data_issues": data_issues, "trial_census_status": trial_status,
                        "signal_count": int(len(raw_signals)),
                    })
                    continue

                # ── Route: core strategy → core_signals ──
                prices = _enrich_prices(provider, raw_signals, config.start, config.end)
                price_frames.append(prices)
                core_signals[spec.strategy_id] = raw_signals
                core_observations[spec.strategy_id] = observations
                core_prices[spec.strategy_id] = prices
                core_cards[spec.strategy_id] = card
            except Exception as exc:
                errors.append(f"{spec.strategy_id}: {type(exc).__name__}: {exc}")
                strategy_rows.append({"strategy_id": spec.strategy_id, "strategy_version": spec.version,
                                      "card_sha256": card.sha256, "allocation": allocations.get(spec.strategy_id, 0.0),
                                      "engineering_status": "FAILED", "data_status": "UNKNOWN",
                                      "data_issues": "builder_failed", "trial_census_status": "unknown", "error": str(exc)})

        # ═══════════════════════════════════════════════════════════════
        # Phase 1.5: Cross-strategy coordination (方向四)
        # ═══════════════════════════════════════════════════════════════
        coordination_enabled = bool(config.extra.get("evaluation", {}).get("enable_cross_strategy_coordination", False))
        coordination_warnings: list[dict[str, str]] = []
        if coordination_enabled:
            core_signals, coordination_warnings = coordinate_signals(
                project_root, core_signals, staging,
            )
            for warning in coordination_warnings:
                target = warning.get("target")
                for row in strategy_rows:
                    if row.get("strategy_id") == target and row.get("engineering_status") == "PASS":
                        row["engineering_status"] = "WARN"
        if coordination_warnings:
            warnings_frame = pd.DataFrame(coordination_warnings)
            warnings_frame.to_csv(staging / "coordination_warnings.csv", index=False)
            write_json(staging / "coordination_warnings.json", {"warnings": coordination_warnings})

        # ═══════════════════════════════════════════════════════════════
        # Phase 2: Apply multiplicative overlay boosts to core signals
        # ═══════════════════════════════════════════════════════════════
        if overlay_signals and core_signals:
            targets = {
                card.strategy_id: tuple(card.raw.get("signal_definition", {}).get("overlay_targets", ()))
                for card in cards if _is_multiplicative(card)
            }
            core_signals = _apply_multiplicative_overlays(core_signals, overlay_signals, targets)

        # ═══════════════════════════════════════════════════════════════
        # Phase 3: Run scenarios for core strategies (now boosted)
        # ═══════════════════════════════════════════════════════════════
        for spec, card in zip(specs, cards):
            try:
                if _is_multiplicative(card):
                    continue
                if spec.strategy_id not in core_signals:
                    continue
                strategy_dir = staging / "strategies" / spec.strategy_id
                # Phase 3 must be independently safe to rerun.  A strategy
                # can reach this phase after a data-blocked/empty-signal
                # branch or after a partial prior phase, so do not rely on
                # Phase 1 having created the directory.
                strategy_dir.mkdir(parents=True, exist_ok=True)
                raw_signals = core_signals[spec.strategy_id]
                observations = core_observations[spec.strategy_id]
                prices = core_prices[spec.strategy_id]
                card = core_cards[spec.strategy_id]
                allocation = allocations.get(spec.strategy_id, 0.0)
                state = run_states.get(spec.strategy_id, "ACTIVE")

                pit_rejections = validate_known_at(raw_signals)
                pit_rejections.to_parquet(strategy_dir / "signal_rejections.parquet", index=False)
                if not pit_rejections.empty:
                    raise RuntimeError(f"PIT validation rejected {len(pit_rejections)} signal rows")

                for scenario in scenario_list:
                    if scenario.entry_model not in card.allowed_entry_models:
                        raise ValueError(
                            f"scenario entry_model {scenario.entry_model!r} is not allowed by card "
                            f"{card.strategy_id}: {sorted(card.allowed_entry_models)}"
                        )
                    card_exec = card.raw.get('execution', {})
                    card_stop_loss_pct = float(card_exec.get('stop_loss_pct', 0.0))
                    card_trailing_stop_pct = float(card_exec.get('trailing_stop_pct', 0.0))
                    # Every runnable strategy gets a fully-funded independent
                    # sleeve so that Active and Shadow candidates are comparable.
                    standalone_executions, standalone_daily, standalone_holdings = _scenario_run(
                        root, spec, raw_signals, prices, calendar, benchmark, scenario, 1.0, config,
                        card_stop_loss_pct=card_stop_loss_pct,
                        card_trailing_stop_pct=card_trailing_stop_pct,
                    )
                    scenario_dir = strategy_dir / "scenarios" / scenario.scenario_id
                    scenario_dir.mkdir(parents=True, exist_ok=True)
                    standalone_dir = strategy_dir / "standalone" / scenario.scenario_id
                    standalone_dir.mkdir(parents=True, exist_ok=True)
                    prepared = _prepare_signals(raw_signals, spec, config.run_id, scenario, allocation if state == "ACTIVE" else 0.0)
                    prepared.to_parquet(scenario_dir / "signal_board.parquet", index=False)
                    standalone_prepared = _prepare_signals(raw_signals, spec, config.run_id, scenario, 1.0)
                    standalone_prepared.to_parquet(standalone_dir / "signal_board.parquet", index=False)
                    standalone_executions.to_parquet(standalone_dir / "execution_board.parquet", index=False)
                    standalone_holdings.to_parquet(standalone_dir / "holdings.parquet", index=False)
                    standalone_daily.to_parquet(standalone_dir / "daily_strategy_pnl.parquet", index=False)
                    standalone_daily = standalone_daily.copy()
                    standalone_daily["run_state"] = state
                    standalone_daily["family_id"] = family_ids.get(spec.strategy_id, "unclassified")
                    standalone_daily["measurement_scope"] = "standalone"
                    standalone_daily_frames.append(standalone_daily)
                    standalone_holdings_frames.append(standalone_holdings)
                    standalone_execution_frames.append(standalone_executions)
                    if state == "ACTIVE":
                        executions, daily, holdings = _scenario_run(
                            root, spec, raw_signals, prices, calendar, benchmark, scenario, allocation, config,
                            card_stop_loss_pct=card_stop_loss_pct,
                            card_trailing_stop_pct=card_trailing_stop_pct,
                        )
                        executions.to_parquet(scenario_dir / "execution_board.parquet", index=False)
                        holdings.to_parquet(scenario_dir / "holdings.parquet", index=False)
                        daily.to_parquet(scenario_dir / "daily_strategy_pnl.parquet", index=False)
                        daily_frames.append(daily)
                        holdings_frames.append(holdings)
                        execution_frames.append(executions)
                        if scenario.scenario_id == config.primary_scenario:
                            primary_holdings_frames.append(holdings)
                    if scenario.scenario_id == config.primary_scenario:
                        observations.to_parquet(strategy_dir / "signal_observations.parquet", index=False)
                        _legacy_diff(root, strategy_dir, prepared, spec.strategy_id)
            except Exception as exc:
                errors.append(f"{spec.strategy_id} Phase3: {type(exc).__name__}: {exc}")
                strategy_rows.append({"strategy_id": spec.strategy_id, "strategy_version": spec.version,
                                      "card_sha256": card.sha256, "allocation": allocations.get(spec.strategy_id, 0.0),
                                      "run_state": run_states.get(spec.strategy_id, "ACTIVE"),
                                      "family_id": family_ids.get(spec.strategy_id, "unclassified"),
                                      "engineering_status": "FAILED", "data_status": "UNKNOWN",
                                      "data_issues": "scenario_execution_failed", "trial_census_status": "unknown", "error": str(exc)})
                continue

        if not standalone_daily_frames:
            import sys as _sys

            print("COLLECTED_ERRORS:", errors, file=_sys.stderr)
            raise RuntimeError("all selected strategies failed")
        if errors:
            raise RuntimeError("run incomplete; one or more selected strategies failed")

        # ── Build engineering status rows ──
        for spec, card in zip(specs, cards):
            if _is_multiplicative(card):
                continue
            if spec.strategy_id not in core_signals:
                continue
            sid = spec.strategy_id
            raw_signals = core_signals[sid]
            source_items = [snapshot_by_name.get(str(item.get("logical_name"))) for item in card.data_sources]
            source_items = [item for item in source_items if item is not None]
            source_fingerprint = (
                __import__("hashlib").sha256(
                    "|".join(sorted(item.fingerprint for item in source_items)).encode()
                ).hexdigest() if source_items else "unknown"
            )
            trial_status = str(card.raw.get("evidence", {}).get("trial_census_status", "missing"))
            data_status = ("BLOCK" if any(item.status == "BLOCK" for item in source_items)
                           else "WARN" if any(item.status == "WARN" for item in source_items) else "PASS")
            data_issues = ";".join(sorted({issue for item in source_items for issue in item.issues}))
            strategy_rows.append({
                "strategy_id": sid, "strategy_version": spec.version,
                "card_sha256": card.sha256, "allocation": allocations.get(sid, 0.0),
                "run_state": run_states.get(sid, "ACTIVE"),
                "family_id": family_ids.get(sid, "unclassified"),
                "engineering_status": "PASS", "data_status": data_status,
                "data_issues": data_issues, "trial_census_status": trial_status,
                "signal_count": int(len(raw_signals)),
            })

        # ── Independent strategy evidence + active portfolio aggregation ──
        standalone_all_daily = pd.concat(standalone_daily_frames, ignore_index=True)
        standalone_primary_daily = standalone_all_daily[
            standalone_all_daily.scenario_id.eq(config.primary_scenario)
        ].copy()
        standalone_all_daily.to_parquet(staging / "standalone_strategy_daily_pnl.parquet", index=False)
        if standalone_execution_frames:
            pd.concat(standalone_execution_frames, ignore_index=True).to_parquet(
                staging / "standalone_execution_board.parquet", index=False
            )
        if standalone_holdings_frames:
            pd.concat(standalone_holdings_frames, ignore_index=True).to_parquet(
                staging / "standalone_holdings.parquet", index=False
            )
        shadow_only = not daily_frames
        if shadow_only:
            if standalone_primary_daily.empty:
                raise RuntimeError("no runnable strategy produced an executable standalone daily ledger")
            # A shadow-only admission book is valid evidence, but it must not
            # manufacture an ACTIVE portfolio. Keep the standalone streams as
            # the primary evidence and emit a zero-exposure cash baseline.
            all_daily = standalone_all_daily.copy()
            primary_daily = standalone_primary_daily.copy()
        else:
            all_daily = pd.concat(daily_frames, ignore_index=True)
            primary_daily = all_daily[all_daily.scenario_id.eq(config.primary_scenario)].copy()
        # Base allocation from config
        primary_daily["portfolio_allocation"] = (
            primary_daily["strategy_id"].map(allocations).fillna(0.0)
        )
        if shadow_only:
            for column in (
                "active_positions", "active_tranches", "requested_notional",
                "filled_notional", "capital_usage",
            ):
                if column in primary_daily.columns:
                    primary_daily[column] = 0.0
        portfolio = primary_daily.groupby("trade_date", as_index=False).agg(
            gross_return=("gross_return", lambda s: float((s * primary_daily.loc[s.index, "portfolio_allocation"]).sum())),
            entry_cost_return=("entry_cost_return", lambda s: float((s * primary_daily.loc[s.index, "portfolio_allocation"]).sum())),
            exit_cost_return=("exit_cost_return", lambda s: float((s * primary_daily.loc[s.index, "portfolio_allocation"]).sum())),
            net_return=("net_return", lambda s: float((s * primary_daily.loc[s.index, "portfolio_allocation"]).sum())),
            capital_usage=("capital_usage", lambda s: float((s * primary_daily.loc[s.index, "portfolio_allocation"]).sum())),
            active_positions=("active_positions", "sum"), active_tranches=("active_tranches", "sum"),
            requested_notional=("requested_notional", "sum"), filled_notional=("filled_notional", "sum"),
        )
        portfolio["cash_weight"] = 1.0 - portfolio["capital_usage"]
        benchmark_map = benchmark.set_index("trade_date")["daily_return"]
        portfolio["benchmark_return"] = portfolio.trade_date.map(benchmark_map).fillna(0.0)
        portfolio["full_benchmark_excess"] = portfolio.net_return - portfolio.benchmark_return
        portfolio["capital_matched_excess"] = portfolio.net_return - portfolio.capital_usage * portfolio.benchmark_return
        portfolio["capital_base_cny"] = config.capital_base_cny
        portfolio["turnover"] = portfolio["filled_notional"] / config.capital_base_cny
        portfolio["nav"] = (1.0 + portfolio.net_return).cumprod()
        if (portfolio.capital_usage > 1.000001).any():
            raise ValueError("portfolio capital usage exceeds one")
        portfolio.to_parquet(staging / "portfolio_daily_pnl.parquet", index=False)
        all_holdings = pd.DataFrame()
        if primary_holdings_frames:
            all_holdings = pd.concat(primary_holdings_frames, ignore_index=True)
            all_holdings.to_parquet(staging / "portfolio_holdings.parquet", index=False)
        all_daily.to_parquet(staging / "all_strategy_daily_pnl.parquet", index=False)
        all_executions = pd.concat(
            execution_frames if execution_frames else standalone_execution_frames,
            ignore_index=True,
        )
        all_executions.to_parquet(staging / "all_execution_board.parquet", index=False)
        strategy_frame = pd.concat([
            strategy_board_extended(group) for _, group in standalone_primary_daily.groupby(["strategy_id", "strategy_version"], dropna=False)
        ], ignore_index=True) if not standalone_primary_daily.empty else pd.DataFrame()
        if not strategy_frame.empty:
            strategy_frame["run_state"] = strategy_frame["strategy_id"].map(run_states).fillna("ACTIVE")
            strategy_frame["family_id"] = strategy_frame["strategy_id"].map(family_ids).fillna("unclassified")
        add_evidence_status(strategy_frame).to_csv(staging / review_artifact_filename("single_strategy_board"), index=False)
        periods = period_board(standalone_all_daily, config.periods)
        add_evidence_status(periods).to_csv(staging / review_artifact_filename("period_board"), index=False)
        add_evidence_status(yearly_board(standalone_primary_daily)).to_csv(staging / review_artifact_filename("yearly_board"), index=False)
        standalone_executions = pd.concat(standalone_execution_frames, ignore_index=True)
        add_evidence_status(execution_board(standalone_executions, standalone_all_daily, config.periods)).to_csv(staging / review_artifact_filename("execution_cost_board"), index=False)
        capacity = add_evidence_status(capacity_board(standalone_executions, standalone_all_daily, config.periods))
        capacity.to_csv(staging / review_artifact_filename("capacity_board"), index=False)
        standalone_holdings = pd.concat(standalone_holdings_frames, ignore_index=True) if standalone_holdings_frames else pd.DataFrame()
        add_evidence_status(overlap_risk_board(standalone_primary_daily, holdings=standalone_holdings, cards=cards)).to_csv(staging / review_artifact_filename("overlap_risk_board"), index=False)
        contribution_daily = primary_daily.copy()
        contribution_daily["portfolio_contribution"] = contribution_daily["net_return"] * contribution_daily["portfolio_allocation"]
        contribution = pd.concat([
            strategy_board_extended(group.rename(columns={"portfolio_contribution": "net_return"}))
            for _, group in contribution_daily.drop(columns=["net_return"]).groupby(["strategy_id", "strategy_version"], dropna=False)
        ], ignore_index=True) if not contribution_daily.empty else pd.DataFrame()
        if not contribution.empty:
            contribution["run_state"] = "SHADOW" if shadow_only else "ACTIVE"
            contribution["measurement_scope"] = (
                "standalone_shadow_zero_portfolio" if shadow_only else "portfolio_contribution"
            )
        contribution.to_csv(staging / review_artifact_filename("portfolio_contribution_board"), index=False)
        style = pd.DataFrame()
        if primary_holdings_frames:
            all_holdings = pd.concat(primary_holdings_frames, ignore_index=True)
            held_keys = all_holdings[["stock_code", "trade_date"]].drop_duplicates()
            style_prices = []
            held_codes = held_keys["stock_code"].drop_duplicates().tolist()
            if len(held_codes) <= 5000:
                for price_frame in price_frames:
                    part = price_frame.merge(held_keys, on=["stock_code", "trade_date"], how="inner")
                    if part.empty:
                        continue
                    basics = provider.read(
                        "daily_basic",
                        DataRequest.build(
                            start=config.start, end=config.end,
                            stock_codes=part["stock_code"].drop_duplicates().tolist(),
                        ),
                    )
                    if not basics.empty:
                        keep = [c for c in ["stock_code", "trade_date", "circ_mv_cny", "turnover_rate_f_pct"] if c in basics.columns]
                        part = part.merge(basics[keep], on=["stock_code", "trade_date"], how="left", validate="one_to_one")
                    style_prices.append(part)
            style_panel = (
                pd.concat(style_prices, ignore_index=True).drop_duplicates(["stock_code", "trade_date"])
                if style_prices else pd.DataFrame()
            )
            style = add_evidence_status(style_attribution(all_holdings, style_panel))
            style.to_csv(staging / review_artifact_filename("style_attribution_board"), index=False)
        else:
            # Shadow-only books intentionally have no portfolio holdings from
            # which to estimate style exposures.  Persist an explicit,
            # strategy-level observation status rather than omitting the board
            # and making the evidence look accidentally missing.
            style = pd.DataFrame({
                "strategy_id": sorted(strategy_frame["strategy_id"].dropna().unique())
                if not strategy_frame.empty else [],
                "exposure_status": "NOT_APPLICABLE_OBSERVATION_ONLY",
                "evidence_status": "not_applicable_observation_only",
            })
            style.to_csv(staging / review_artifact_filename("style_attribution_board"), index=False)
        weights = allocations
        candidate_grid = config.extra.get("evaluation", {}).get("combo_candidate_weights", {})
        combo = combination_board(primary_daily, weights, candidate_weights=candidate_grid)
        add_evidence_status(combo).to_csv(staging / review_artifact_filename("combo_marginal_board"), index=False)
        runtime_records = provider.snapshot()["reads"]
        for row in strategy_rows:
            if row.get("engineering_status") not in ("PASS", "OVERLAY_SKIPPED"):
                continue
            sid = row["strategy_id"]
            matching = [c for c in cards if hasattr(c, 'strategy_id') and c.strategy_id == sid]
            if not matching:
                continue
            card = matching[0]
            required_ids = {canonical_dataset_id(str(item.get("logical_name"))) for item in card.data_sources}
            required_ids.update({"stk_limit", "stock_basic", "trade_calendar", "benchmark_csi1000", "universe_csi1000"})
            relevant = [record for record in runtime_records if record["dataset_id"] in required_ids]
            statuses = {record["status"] for record in relevant}
            issues = sorted({issue for record in relevant for issue in record["issues"]})
            row["data_status"] = "BLOCK" if "BLOCK" in statuses else ("WARN" if "WARN" in statuses else "PASS")
            row["data_issues"] = ";".join(issues)
        engineering = pd.DataFrame(strategy_rows)
        engineering.to_csv(staging / "engineering_status.csv", index=False)

        # ── Risk budget validation ──
        risk_violation_frame = pd.DataFrame()
        if not all_holdings.empty and runtime_specs:
            spec_objects = []
            for spec in specs:
                rs_dict = runtime_specs.get(spec.strategy_id)
                if rs_dict:
                    class MockSpec:
                        def __init__(self, d):
                            self.strategy_id = d["strategy_id"]
                            self.max_portfolio_weight = d.get("max_portfolio_weight")
                            self.max_single_name_weight = d.get("max_single_name_weight")
                            self.max_industry_weight = d.get("max_industry_weight")
                    spec_objects.append(MockSpec(rs_dict))
            violations = validate_risk_budget(
                all_holdings, spec_objects,
                None,
            )
            if violations:
                risk_violation_frame = pd.DataFrame([
                    {"strategy_id": sid, "violation": violation}
                    for sid, values in violations.items() for violation in values
                ])
                write_risk_budget_violations(
                    violations,
                    str(staging / "risk_budget_violations.json"),
                )
                for sid, vlist in violations.items():
                    for v in vlist:
                        errors.append(f"risk_budget:{sid}:{v}")
                        for row in strategy_rows:
                            if row.get("strategy_id") == sid and row.get("engineering_status") == "PASS":
                                row["engineering_status"] = "RISK_BLOCKED"

        if errors:
            raise RuntimeError("run failed mandatory risk validation")

        # ── Trial census with signal detail ──
        all_signal_frames: dict[str, pd.DataFrame] = {}
        for spec in specs:
            if spec.strategy_id in core_signals:
                all_signal_frames[spec.strategy_id] = core_signals[spec.strategy_id]
            elif spec.strategy_id in overlay_signals:
                all_signal_frames[spec.strategy_id] = overlay_signals[spec.strategy_id]
        # Build holdings dict for trial census outcome tracking
        holdings_by_strategy: dict[str, pd.DataFrame] = {}
        for h in primary_holdings_frames:
            if not h.empty and "strategy_id" in h.columns:
                sid = str(h["strategy_id"].iloc[0])
                holdings_by_strategy[sid] = h

        trial_report = produce_trial_census_report(
            cards,
            signal_frames=all_signal_frames if all_signal_frames else None,
            holdings_frames=holdings_by_strategy if holdings_by_strategy else None,
        )
        trial_report["census"].to_csv(staging / "trial_census_board.csv", index=False)
        trial_report["signal_detail"].to_csv(staging / "trial_census_signal_detail.csv", index=False)
        if not trial_report["outcomes"].empty:
            trial_report["outcomes"].to_csv(staging / "trial_census_signal_outcomes.csv", index=False)

        # ── Update engineering with trial census feedback ──
        trial_census_df = trial_report["census"]
        if not trial_census_df.empty:
            for row in strategy_rows:
                sid = row["strategy_id"]
                match = trial_census_df[trial_census_df["strategy_id"] == sid]
                if not match.empty:
                    row["trial_census_status"] = match.iloc[0]["trial_census_status"]
            engineering = pd.DataFrame(strategy_rows)
            engineering.to_csv(staging / "engineering_status.csv", index=False)

        decisions = decision_table(
            strategy_frame, periods, engineering, primary_scenario=config.primary_scenario,
            combo_marginal=combo, capacity=capacity, style_attribution=style,
            forward_evidence=pd.DataFrame(), risk_violations=risk_violation_frame,
            overlap_risk=pd.read_csv(staging / review_artifact_filename("overlap_risk_board")),
            defer_return_gate=bool(config.extra.get("admission", {}).get("defer_return_gate", False)),
        )
        decisions.to_csv(staging / review_artifact_filename("decision_table"), index=False)
        allocation_ledger(base_allocation).to_csv(staging / "allocation_ledger.csv", index=False)
        regime_prices = provider.read("benchmark_csi1000", DataRequest.build(start=config.start, end=config.end)).copy()
        regime_prices["stock_code"] = "CSI1000"
        provider_snapshot = provider.snapshot()
        write_json(staging / "data_snapshot.json", provider_snapshot)
        pd.DataFrame(provider_snapshot["reads"]).to_csv(staging / "data_read_audit.csv", index=False)
        health_frame = pd.DataFrame(provider_snapshot["reads"])
        health_frame["logical_name"] = health_frame["dataset_id"]
        health_frame["issues"] = health_frame["issues"].map(lambda values: ";".join(values))
        cols = [c for c in ["logical_name", "status", "date_min", "date_max", "row_count", "issues", "unit_contract"] if c in health_frame.columns]
        health_frame[cols].to_csv(
            staging / "data_health_board.csv", index=False
        )
        pd.DataFrame(provider_snapshot["coverage"]).to_csv(staging / "data_coverage_board.csv", index=False)
        health_status = "BLOCK" if health_frame.status.eq("BLOCK").any() else "PASS"
        snapshot, activation = build_activation(
            regime_prices, decisions, extension_resource(project_root, "config", "regime", "activation_policy.dev.yaml"),
            trade_date=config.end, health_status=health_status,
        )
        snapshot["input_fingerprints"] = [provider_snapshot["snapshot_sha256"]]
        write_json(staging / "regime_snapshot.json", snapshot)
        activation.to_csv(staging / "activation_plan.csv", index=False)
        # Output daily regime activation plan if available
        if not daily_activation.empty:
            daily_activation.to_csv(staging / "activation_plan_daily.csv", index=False)
        write_json(staging / "data_read_audit.json", provider_snapshot)
        contract = optional_contract_info()
        metrics_result = optional_calculate_metrics(portfolio.set_index("trade_date")["net_return"])
        if metrics_result is not None:
            write_json(staging / "analysis_v2_metrics.json", metrics_result.__dict__)
        # ── Admission-grade post-processing ──
        from short_alpha_admission.workflows.integration import integrate_admission_features
        integrate_admission_features(
            staging=staging, provider=provider, config=config,
            specs=specs, holdings=all_holdings,
            primary_daily=primary_daily, periods=periods,
        )
        # One compact, segment-level board for human health checks.  It uses
        # the same daily PnL and execution artifacts as the formal review.
        from short_alpha_admission.review.health import health_check_board
        regime_path = staging / "regime_history.parquet"
        regime_frame = pd.read_parquet(regime_path) if regime_path.exists() else pd.DataFrame()
        health = health_check_board(
            primary_daily,
            executions=all_executions[all_executions.scenario_id.eq(config.primary_scenario)]
            if "scenario_id" in all_executions else all_executions,
            regime_history=regime_frame,
            periods=config.periods,
        )
        if not health.empty:
            health.to_csv(staging / review_artifact_filename("health_check_board"), index=False)
        from short_alpha_admission.review.lhb import lhb_diagnosis_board
        lhb_board = lhb_diagnosis_board(
            all_executions[all_executions.scenario_id.eq(config.primary_scenario)]
            if "scenario_id" in all_executions else all_executions,
            primary_daily,
        )
        if not lhb_board.empty:
            lhb_board.to_csv(staging / review_artifact_filename("lhb_diagnosis_board"), index=False)
        # ``periods`` above is the rendered period-board DataFrame.  Gate
        # review needs the immutable PeriodSpec from config, otherwise a
        # complete run can fail while writing its final evidence artifacts.
        activation_gate = activation_gate_board(primary_daily, daily_activation, periods=config.periods)
        if not activation_gate.empty:
            activation_gate.to_csv(staging / review_artifact_filename("activation_gate_board"), index=False)
        review_values = [review_decision_from_admission(value) for value in decisions.get("admission_decision", [])]
        if any(value is ReviewDecision.REJECT for value in review_values):
            review_decision = ReviewDecision.REJECT.value
        elif review_values and all(value is ReviewDecision.OK for value in review_values):
            review_decision = ReviewDecision.OK.value
        else:
            review_decision = ReviewDecision.NO_DECISION.value
        # A data preflight block records the source evidence but does not
        # constitute a completed run.  The run stage remains explicitly
        # absent in the manifest, even if diagnostic partial artifacts exist.
        workflow_run_status = (
            RunStatus.SUCCEEDED.value
            if preflight_status == PreflightStatus.READY.value
            else None
        )
        validate_stage_state(
            preflight_status,
            workflow_run_status,
            review_decision,
            allow_in_progress=False,
        )
        overall_status = derive_overall_status(preflight_status, workflow_run_status, review_decision)
        manifest = {
            "schema_version": "admission_manifest/1.1", "run_id": config.run_id, "mode": config.mode,
            "start": config.start, "end": config.end, "sleeve_mode": config.sleeve_mode,
            "strategies": strategy_rows, "primary_scenario": config.primary_scenario,
            "scenarios": [scenario.__dict__ for scenario in scenario_list],
            "periods": config.periods.__dict__, "benchmark_id": config.benchmark_id,
            "pit_contract": {"future_returns_in_signal_layer": False, "signal_schema": "signal_board/1.1"},
            "measurement_scope": "standalone_shadow_zero_portfolio" if shadow_only else "portfolio",
            "market_data": {"provider_id": provider.provider_id, "api_version": provider.api_version,
                            "snapshot_sha256": provider_snapshot["snapshot_sha256"],
                            "strict": config.data.strict},
            "plugins": {
                "strategy_catalog": [
                    {
                        "distribution": spec.plugin_distribution,
                        "version": spec.plugin_version,
                        "api_version": spec.plugin_api_version,
                        "source_hash": spec.plugin_source_hash,
                        "entry_point": spec.plugin_entry_point,
                    }
                    for spec in specs
                ],
                "data_source": {
                    **dict(getattr(provider, "plugin_metadata", {})),
                    "provider_id": provider.provider_id,
                    "provider_api_version": provider.api_version,
                },
            },
            "analysis_v2": ({"status": "AVAILABLE", "package_version": contract.package_version,
                              "api_version": contract.api_version, "lock_file": "dependency/analysis_v2.lock.yaml",
                              "lock_sha256": sha256_file(project_root / "dependency" / "analysis_v2.lock.yaml")}
                            if contract is not None else {"status": "UNAVAILABLE"}),
            "resolved_config": {"schema_version": config.schema_version, "run_id": config.run_id,
                                "start": config.start, "end": config.end, "primary_scenario": config.primary_scenario,
                                "allocations": [item.__dict__ for item in config.allocations],
                                "config_sha256": config_sha256},
            "runtime_source_sha256": source_tree_hash(project_root / "src"),
            "accounting_schema_version": "chronological_capital_v2",
            "coordination_warnings": coordination_warnings,
            "preflight_report": "preflight_report.json",
            "run_plan": "run_plan.json",
            "preflight_status": preflight_status,
            "run_status": workflow_run_status,
            "review_decision": review_decision,
            "overall_status": overall_status,
            "git": git_state(root), "errors": errors,
        }
        write_json(staging / "manifest.json", manifest)
        write_json(staging / "run_status.json", {"schema_version": "run_status/1.0", "run_id": config.run_id,
                                                   "status": "PARTIAL" if errors else "COMPLETE", "errors": errors,
                                                   "preflight_status": preflight_status,
                                                   "run_status": workflow_run_status,
                                                   "review_decision": review_decision,
                                                   "overall_status": overall_status})
        publish_run(staging, final)
        manifest["artifacts"] = artifact_hashes(final)
        write_json(final / "manifest.json", manifest)
        return final
    except Exception as exc:
        failed_run_status = (
            None
            if preflight_status == PreflightStatus.BLOCKED.value
            else RunStatus.FAILED.value
        )
        # A failed run never has a review result.  In particular, do not use
        # ``NO_DECISION`` here: that value belongs to a completed Run whose
        # Review stage could not reach a conclusion.
        failed_review_decision = None
        validate_stage_state(
            preflight_status,
            failed_run_status,
            failed_review_decision,
            allow_in_progress=False,
        )
        write_json(staging / "run_status.json", {"schema_version": "run_status/1.1", "run_id": config.run_id,
                                                   "status": "FAILED", "errors": errors + [str(exc)],
                                                   "preflight_status": preflight_status,
                                                   "run_status": failed_run_status,
                                                   "review_decision": failed_review_decision,
                                                   "overall_status": derive_overall_status(
                                                       preflight_status,
                                                       failed_run_status,
                                                       failed_review_decision,
                                                   )})
        raise
