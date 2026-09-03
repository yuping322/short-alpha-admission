from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import math
from pathlib import Path
from typing import Any

import yaml

from short_alpha_admission.infrastructure.paths import resolve_output_root, resolve_project_path


@dataclass(frozen=True)
class PeriodSpec:
    research: tuple[str, str] = ("2021-01-01", "2023-12-31")
    validation: tuple[str, str] = ("2024-01-01", "2024-12-31")
    lockbox: tuple[str, str] = ("2025-01-01", "2026-12-31")

    def __post_init__(self) -> None:
        parsed: dict[str, tuple[date, date]] = {}
        for name in ("research", "validation", "lockbox"):
            pair = getattr(self, name)
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ValueError(f"{name} period must contain start and end")
            try:
                start, end = (date.fromisoformat(str(value)[:10]) for value in pair)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{name} period must contain valid ISO dates") from exc
            if start > end:
                raise ValueError(f"{name} period start must not be after end")
            parsed[name] = (start, end)
        if parsed["research"][1] >= parsed["validation"][0]:
            raise ValueError("research and validation periods must not overlap")
        if parsed["validation"][1] > parsed["lockbox"][0]:
            raise ValueError("validation and lockbox periods must not overlap beyond their boundary")

    def label(self, date: Any) -> str:
        value = str(date)[:10]
        # When validation and lockbox share a boundary date, the boundary is
        # the first lockbox observation.  This keeps the profile's published
        # intervals literal while avoiding double counting that session.
        lockbox_start = getattr(self, "lockbox")[0]
        validation_start, validation_end = getattr(self, "validation")
        if value == lockbox_start and validation_start <= value <= validation_end:
            return "lockbox"
        for name in ("research", "validation", "lockbox"):
            start, end = getattr(self, name)
            if start <= value <= end:
                return name
        return "out_of_sample"


@dataclass(frozen=True)
class ExecutionScenario:
    scenario_id: str
    entry_model: str
    one_way_cost: float
    participation_rate: float
    min_amount_cny: float
    max_open_gap: float
    stop_loss_pct: float = 0.0
    trailing_stop_pct: float = 0.0


@dataclass(frozen=True)
class StrategyAllocation:
    strategy_id: str
    version: str | None
    allocation: float
    enabled: bool = True
    run_state: str = "ACTIVE"
    family_id: str | None = None

    @property
    def participates_in_portfolio(self) -> bool:
        return self.enabled and self.run_state == "ACTIVE" and self.allocation > 0

    @property
    def is_runnable(self) -> bool:
        return self.enabled and self.run_state in {"ACTIVE", "SHADOW"}

    @property
    def is_inventory_only(self) -> bool:
        """Whether this row is tracked but intentionally excluded from a run."""
        return self.enabled and self.run_state in {
            "DATA_BLOCKED", "ERROR_BLOCKED", "REJECTED", "SUPERSEDED", "ARCHIVED",
        }


@dataclass(frozen=True)
class DataConfig:
    provider: str = "default"
    root: str | None = None
    strict: bool = True


@dataclass(frozen=True)
class RunConfig:
    schema_version: str
    mode: str
    run_id: str
    start: str
    end: str | None
    periods: PeriodSpec
    benchmark_id: str
    sleeve_mode: str
    allocations: tuple[StrategyAllocation, ...]
    scenarios: tuple[ExecutionScenario, ...]
    primary_scenario: str
    capital_base_cny: float
    block_st: bool
    block_suspended: bool
    block_limit_locked: bool
    block_b_share: bool = True
    block_star_board: bool = True
    max_exit_delay: int = 5
    renormalize_after_reject: bool = False
    output_root: Path = Path("var/short_alpha_review/runs")
    data: DataConfig = field(default_factory=DataConfig)
    fingerprint_inputs: bool = True
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def primary(self) -> ExecutionScenario:
        for scenario in self.scenarios:
            if scenario.scenario_id == self.primary_scenario:
                return scenario
        raise KeyError(f"primary execution scenario not found: {self.primary_scenario}")

    def scenario(self, scenario_id: str) -> ExecutionScenario:
        for scenario in self.scenarios:
            if scenario.scenario_id == scenario_id:
                return scenario
        raise KeyError(f"execution scenario not found: {scenario_id}")


def _as_pair(value: Any, default: tuple[str, str]) -> tuple[str, str]:
    if value is None:
        return default
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError("period must be a two-item [start, end] sequence")
    return str(value[0])[:10], str(value[1])[:10]


def _periods(raw: dict[str, Any]) -> PeriodSpec:
    return PeriodSpec(
        research=_as_pair(raw.get("research"), PeriodSpec.research),
        validation=_as_pair(raw.get("validation"), PeriodSpec.validation),
        lockbox=_as_pair(raw.get("lockbox"), PeriodSpec.lockbox),
    )


def _scenario_id(entry: str, cost: float, participation: float) -> str:
    cost_bps = int(round(cost * 10000))
    participation_pct = format(participation * 100, "g").replace(".", "p")
    return f"{entry}_{cost_bps}bp_{participation_pct}pct"


def _scenarios(raw: dict[str, Any]) -> tuple[ExecutionScenario, ...]:
    entries = raw.get("scenarios") or [raw.get("default_entry", "next_vwap")]
    costs = raw.get("one_way_costs") or [0.0015]
    participation = float(raw.get("participation_rate", 0.02))
    min_amount = float(raw.get("min_amount_cny", 20_000_000.0))
    max_gap = float(raw.get("max_open_gap", 0.07))
    stop_loss_pct = float(raw.get("stop_loss_pct", 0.0))
    trailing_stop_pct = float(raw.get("trailing_stop_pct", 0.0))
    scenarios = []
    for entry in entries:
        for cost in costs:
            scenarios.append(ExecutionScenario(
                scenario_id=_scenario_id(str(entry), float(cost), participation),
                entry_model=str(entry), one_way_cost=float(cost),
                participation_rate=participation, min_amount_cny=min_amount,
                max_open_gap=max_gap,
                stop_loss_pct=stop_loss_pct,
                trailing_stop_pct=trailing_stop_pct,
            ))
    return tuple(scenarios)


def load_config(path: Path, *, project_root: Path, run_id: str | None = None, start: str | None = None,
                end: str | None = None, output_root: Path | None = None,
                weights_text: str | None = None, cost: float | None = None,
                capital_base_cny: float | None = None, min_amount_cny: float | None = None,
                max_open_gap: float | None = None, participation_rate: float | None = None) -> RunConfig:
    project_root = Path(project_root).expanduser().resolve()
    path = resolve_project_path(project_root, path)
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    run = raw.get("run", {})
    execution = raw.get("execution", {})
    portfolio = raw.get("portfolio", {})
    evaluation = raw.get("evaluation", {})
    period_raw = raw.get("periods", {})
    data_raw = raw.get("data", {})
    allocations = tuple(
        StrategyAllocation(
            strategy_id=str(item["strategy_id"]),
            version=item.get("version"),
            allocation=float(item.get("allocation", 0.0)),
            enabled=bool(item.get("enabled", True)),
            run_state=str(item.get("run_state", "ACTIVE")).upper(),
            family_id=(str(item["family_id"]) if item.get("family_id") is not None else None),
        )
        for item in raw.get("strategies", [])
    )
    if not allocations:
        # Do not infer concrete strategy IDs in the stable core.  A profile or
        # an explicit CLI roster must provide the extension-owned IDs.
        allocations = ()
    if weights_text:
        override_allocations = {}
        for item in weights_text.split(","):
            sid, value = item.split("=", 1)
            override_allocations[sid.strip()] = float(value)
        allocations = tuple(
            StrategyAllocation(
                item.strategy_id, item.version,
                override_allocations.get(item.strategy_id, item.allocation), item.enabled,
                item.run_state, item.family_id,
            )
            for item in allocations
        )
    execution = dict(execution)
    if cost is not None:
        execution["one_way_costs"] = [cost]
    if min_amount_cny is not None:
        execution["min_amount_cny"] = min_amount_cny
    if max_open_gap is not None:
        execution["max_open_gap"] = max_open_gap
    if participation_rate is not None:
        execution["participation_rate"] = participation_rate
    scenario_set = _scenarios(execution)
    primary = execution.get("primary_scenario")
    if primary not in {scenario.scenario_id for scenario in scenario_set}:
        preferred_entry = str(execution.get("default_entry", "next_vwap"))
        preferred = [scenario for scenario in scenario_set if scenario.entry_model == preferred_entry]
        primary = preferred[0].scenario_id if preferred else scenario_set[0].scenario_id
    if primary is None:
        primary = scenario_set[0].scenario_id
    raw_max_exit_delay = execution.get("max_exit_delay", 5)
    if (
        isinstance(raw_max_exit_delay, bool)
        or not isinstance(raw_max_exit_delay, int)
        or raw_max_exit_delay < 0
    ):
        raise ValueError("max_exit_delay must be a non-negative integer")
    configured_end = end if end is not None else run.get("end")
    if configured_end is None:
        lockbox_period = period_raw.get("lockbox")
        if isinstance(lockbox_period, (list, tuple)) and len(lockbox_period) == 2:
            configured_end = lockbox_period[1]
    config = RunConfig(
        schema_version=str(raw.get("schema_version", "admission_config/1.1")),
        mode=str(run.get("mode", raw.get("mode", "admission"))),
        run_id=str(run_id or run.get("run_id", "admission_run")),
        start=str(start or run.get("start", period_raw.get("research", ["2021-01-01"])[0]))[:10],
        end=str(configured_end)[:10] if configured_end is not None else None,
        periods=_periods(period_raw), benchmark_id=str(evaluation.get("benchmark", "csi1000")),
        sleeve_mode=str(evaluation.get("sleeve_mode", "portfolio")), allocations=allocations,
        scenarios=scenario_set, primary_scenario=str(primary),
        capital_base_cny=float(capital_base_cny if capital_base_cny is not None else portfolio.get("capital_base_cny", 10_000_000.0)),
        block_st=bool(execution.get("block_st", True)),
        block_suspended=bool(execution.get("block_suspended", True)),
        block_limit_locked=bool(execution.get("block_limit_locked", True)),
        block_b_share=bool(execution.get("block_b_share", True)),
        block_star_board=bool(execution.get("block_star_board", True)),
        max_exit_delay=raw_max_exit_delay,
        renormalize_after_reject=bool(execution.get("renormalize_after_reject", False)),
        output_root=resolve_output_root(
            project_root,
            output_root if output_root is not None else raw.get("outputs", {}).get("root"),
            kind="runs",
        ),
        data=DataConfig(
            provider=str(data_raw.get("provider", "default")),
            root=str(data_raw["root"]) if data_raw.get("root") is not None else None,
            strict=bool(data_raw.get("strict", True)),
        ),
        fingerprint_inputs=bool(raw.get("outputs", {}).get("fingerprint_inputs", True)),
        extra=raw,
    )
    validate_config(config)
    return config


def validate_config(config: RunConfig) -> None:
    if config.mode not in {"engineering", "backtest", "admission", "paper_replay", "paper_daily"}:
        raise ValueError(f"unsupported run mode: {config.mode}")
    try:
        run_start = date.fromisoformat(config.start)
        run_end = date.fromisoformat(config.end) if config.end else run_start
    except (TypeError, ValueError) as exc:
        raise ValueError("run start/end must be valid ISO dates") from exc
    if run_start > run_end:
        raise ValueError("run start must not be after end")
    parsed_periods: dict[str, tuple[date, date]] = {}
    for name in ("research", "validation", "lockbox"):
        raw_start, raw_end = getattr(config.periods, name)
        try:
            period_start = date.fromisoformat(raw_start)
            period_end = date.fromisoformat(raw_end)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} period must contain valid ISO dates") from exc
        if period_start > period_end:
            raise ValueError(f"{name} period start must not be after end")
        parsed_periods[name] = (period_start, period_end)
    research = parsed_periods["research"]
    validation = parsed_periods["validation"]
    lockbox = parsed_periods["lockbox"]
    if research[1] >= validation[0]:
        raise ValueError("research and validation periods must not overlap")
    # A shared validation/lockbox boundary is an established profile
    # convention; PeriodSpec.label assigns that single day to lockbox.
    if validation[1] > lockbox[0]:
        raise ValueError("validation and lockbox periods must not overlap beyond their boundary")
    if config.sleeve_mode not in {"standalone", "portfolio"}:
        raise ValueError("sleeve_mode must be standalone or portfolio")
    if not config.scenarios:
        raise ValueError("at least one execution scenario is required")
    config.scenario(config.primary_scenario)
    ids = [item.strategy_id for item in config.allocations]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate strategy allocations are not allowed")
    if any(not math.isfinite(item.allocation) or item.allocation < 0 for item in config.allocations):
        raise ValueError("strategy allocations must be finite and non-negative")
    invalid_states = sorted({item.run_state for item in config.allocations} - {
        "ACTIVE", "SHADOW", "DATA_BLOCKED", "ERROR_BLOCKED", "REJECTED",
        "SUPERSEDED", "ARCHIVED",
    })
    if invalid_states:
        raise ValueError(f"unsupported strategy run_state values: {', '.join(invalid_states)}")
    shadow_with_weight = [item.strategy_id for item in config.allocations if item.run_state == "SHADOW" and item.allocation != 0]
    if shadow_with_weight:
        raise ValueError("shadow strategies must have zero allocation: " + ", ".join(shadow_with_weight))
    if config.sleeve_mode == "portfolio":
        active_sum = sum(item.allocation for item in config.allocations if item.participates_in_portfolio)
        if active_sum > 1.000001:
            raise ValueError(f"portfolio allocations must sum to at most one (got {active_sum:.6f})")
    if not math.isfinite(config.capital_base_cny) or config.capital_base_cny <= 0:
        raise ValueError("capital_base_cny must be finite and positive")
    if any(
        not math.isfinite(s.one_way_cost) or s.one_way_cost < 0 or s.one_way_cost >= 1
        for s in config.scenarios
    ):
        raise ValueError("one-way cost must be finite and in [0, 1)")
    if any(
        not math.isfinite(s.participation_rate)
        or s.participation_rate <= 0
        or s.participation_rate > 1
        for s in config.scenarios
    ):
        raise ValueError("participation rate must be in (0, 1]")
    if any(
        not math.isfinite(s.min_amount_cny) or s.min_amount_cny < 0
        for s in config.scenarios
    ):
        raise ValueError("minimum amount must be finite and non-negative")
    if any(
        not math.isfinite(s.max_open_gap) or s.max_open_gap < 0 or s.max_open_gap >= 1
        for s in config.scenarios
    ):
        raise ValueError("maximum open gap must be finite and in [0, 1)")
    allowed_entries = {"next_open", "next_vwap", "next_close"}
    invalid_entries = sorted({s.entry_model for s in config.scenarios} - allowed_entries)
    if invalid_entries:
        raise ValueError("unsupported entry model(s): " + ", ".join(invalid_entries))
    if any(
        not math.isfinite(value) or value < 0 or value >= 1
        for scenario in config.scenarios
        for value in (scenario.stop_loss_pct, scenario.trailing_stop_pct)
    ):
        raise ValueError("stop-loss thresholds must be finite and in [0, 1)")
    if config.max_exit_delay < 0:
        raise ValueError("max_exit_delay must be non-negative")
    if config.renormalize_after_reject:
        raise ValueError("renormalize_after_reject is not supported by the fixed accounting contract")
    if not config.data.provider:
        raise ValueError("data provider id must not be empty")
