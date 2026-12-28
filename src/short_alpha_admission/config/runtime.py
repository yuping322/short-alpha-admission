from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime
import hashlib
import json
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
                start, end = (
                    value.date() if isinstance(value, datetime)
                    else value if isinstance(value, date)
                    else date.fromisoformat(str(value).strip())
                    for value in pair
                )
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
        lockbox_start = self.lockbox[0]
        validation_start, validation_end = self.validation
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
    netted_rebalance: bool = True
    min_commission_cny: float = 0.0


@dataclass(frozen=True)
class StrategyAllocation:
    strategy_id: str
    version: str | None
    allocation: float
    enabled: bool = True
    # ``run_state`` is retained as a read-compatibility field for frozen
    # admission_config/1.1 books.  New profiles use enabled +
    # observe_when_zero; portfolio membership is derived only from allocation.
    run_state: str | None = None
    family_id: str | None = None
    observe_when_zero: bool = False
    disabled_reason: str | None = None
    superseded_by: str | None = None

    @property
    def participation_role(self) -> str:
        if not self.enabled:
            return "DISABLED"
        if self.run_state in {
            "DATA_BLOCKED", "ERROR_BLOCKED", "REJECTED", "SUPERSEDED", "ARCHIVED",
        }:
            return "DISABLED"
        if self.allocation > 0:
            return "ALLOCATED"
        if self.observe_when_zero or self.run_state == "SHADOW":
            return "OBSERVATION"
        return "UNALLOCATED"

    @property
    def participates_in_portfolio(self) -> bool:
        return self.participation_role == "ALLOCATED"

    @property
    def is_runnable(self) -> bool:
        return self.participation_role in {"ALLOCATED", "OBSERVATION"}

    @property
    def is_inventory_only(self) -> bool:
        """Whether this row is tracked but intentionally excluded from a run."""
        return not self.is_runnable


_ALLOWED_STYLE_BUCKET_METRICS = frozenset({"circ_mv_cny", "vol20", "turnover_rate_f_pct", "pb"})
_ALLOWED_STYLE_BUCKET_OPERATORS = frozenset({"lte", "lt", "gte", "gt"})


@dataclass(frozen=True)
class StyleBucketLimit:
    """Coarse PIT style-bucket cap enforced before execution (Scheme A)."""

    bucket_id: str
    metric: str
    operator: str
    threshold: float
    max_weight: float


@dataclass(frozen=True)
class PortfolioRiskConfig:
    """Account-level limits applied after every strategy intent is merged."""

    max_total_weight: float = 1.0
    max_single_name_weight: float = 0.10
    max_industry_weight: float | None = None
    style_bucket_limits: tuple[StyleBucketLimit, ...] = ()
    min_position_notional_cny: float | None = None
    min_order_notional_cny: float | None = None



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
    block_bj_board: bool = False
    max_exit_delay: int = 5
    renormalize_after_reject: bool = False
    output_root: Path = Path("var/short_alpha_review/runs")
    data: DataConfig = field(default_factory=DataConfig)
    fingerprint_inputs: bool = True
    portfolio_risk: PortfolioRiskConfig = field(default_factory=PortfolioRiskConfig)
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
    netted_rebalance = bool(raw.get("netted_rebalance", True))
    min_commission_cny = float(raw.get("min_commission_cny", 0.0))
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
                netted_rebalance=netted_rebalance,
                min_commission_cny=min_commission_cny,
            ))
    return tuple(scenarios)


def config_from_mapping(raw: dict[str, Any], *, project_root: Path,
                        run_id: str | None = None, start: str | None = None,
                        end: str | None = None, output_root: Path | None = None,
                        weights_text: str | None = None, cost: float | None = None,
                        capital_base_cny: float | None = None,
                        min_amount_cny: float | None = None,
                        max_open_gap: float | None = None,
                        participation_rate: float | None = None) -> RunConfig:
    """Build a validated runtime config from a Python mapping.

    Python preset mappings are the v2 source of truth.  ``load_config`` remains
    a legacy reader for immutable v1 YAML artifacts only.
    """
    project_root = Path(project_root).expanduser().resolve()
    raw = dict(raw)
    run = raw.get("run", {})
    execution = raw.get("execution", {})
    portfolio = raw.get("portfolio", {})
    evaluation = raw.get("evaluation", {})
    period_raw = raw.get("periods", {})
    data_raw = raw.get("data", {})
    allocation_rows = []
    for item in raw.get("strategies", []):
        legacy_state = str(item["run_state"]).upper() if item.get("run_state") is not None else None
        enabled = bool(item.get("enabled", True))
        disabled_reason = item.get("disabled_reason")
        if legacy_state in {"DATA_BLOCKED", "ERROR_BLOCKED", "REJECTED", "SUPERSEDED", "ARCHIVED"}:
            disabled_reason = disabled_reason or legacy_state.lower()
        allocation_rows.append(StrategyAllocation(
            strategy_id=str(item["strategy_id"]),
            version=item.get("version"),
            allocation=float(item.get("allocation", 0.0)),
            enabled=enabled,
            run_state=legacy_state,
            family_id=(str(item["family_id"]) if item.get("family_id") is not None else None),
            observe_when_zero=bool(item.get("observe_when_zero", legacy_state == "SHADOW")),
            disabled_reason=(str(disabled_reason) if disabled_reason is not None else None),
            superseded_by=(str(item["superseded_by"]) if item.get("superseded_by") is not None else None),
        ))
    allocations = tuple(allocation_rows)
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
                strategy_id=item.strategy_id, version=item.version,
                allocation=override_allocations.get(item.strategy_id, item.allocation), enabled=item.enabled,
                run_state=item.run_state, family_id=item.family_id,
                observe_when_zero=item.observe_when_zero, disabled_reason=item.disabled_reason,
                superseded_by=item.superseded_by,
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
        portfolio_risk=PortfolioRiskConfig(
            max_total_weight=float((portfolio.get("risk_limits") or {}).get("max_total_weight", 1.0)),
            max_single_name_weight=float((portfolio.get("risk_limits") or {}).get("max_single_name_weight", 0.10)),
            max_industry_weight=(
                float((portfolio.get("risk_limits") or {})["max_industry_weight"])
                if (portfolio.get("risk_limits") or {}).get("max_industry_weight") is not None
                else None
            ),
            style_bucket_limits=_parse_style_bucket_limits(
                (portfolio.get("risk_limits") or {}).get("style_bucket_limits")
            ),
            min_position_notional_cny=(
                float((portfolio.get("risk_limits") or {})["min_position_notional_cny"])
                if (portfolio.get("risk_limits") or {}).get("min_position_notional_cny") is not None
                else None
            ),
            min_order_notional_cny=(
                float((portfolio.get("risk_limits") or {})["min_order_notional_cny"])
                if (portfolio.get("risk_limits") or {}).get("min_order_notional_cny") is not None
                else None
            ),
        ),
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


def load_config(path: Path, *, project_root: Path, run_id: str | None = None,
                start: str | None = None, end: str | None = None,
                output_root: Path | None = None, weights_text: str | None = None,
                cost: float | None = None, capital_base_cny: float | None = None,
                min_amount_cny: float | None = None,
                max_open_gap: float | None = None,
                participation_rate: float | None = None) -> RunConfig:
    """Read a legacy YAML config.

    Public commands no longer accept paths; this function is intentionally
    retained so old immutable artifacts remain reviewable.
    """
    project_root = Path(project_root).expanduser().resolve()
    path = resolve_project_path(project_root, path)
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"runtime config must be a YAML mapping: {path}")
    return config_from_mapping(
        raw,
        project_root=project_root,
        run_id=run_id,
        start=start,
        end=end,
        output_root=output_root,
        weights_text=weights_text,
        cost=cost,
        capital_base_cny=capital_base_cny,
        min_amount_cny=min_amount_cny,
        max_open_gap=max_open_gap,
        participation_rate=participation_rate,
    )


def _parse_style_bucket_limits(raw: Any) -> tuple[StyleBucketLimit, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)):
        raise ValueError("portfolio.risk_limits.style_bucket_limits must be a list")
    limits: list[StyleBucketLimit] = []
    for item in raw:
        if isinstance(item, StyleBucketLimit):
            limits.append(item)
            continue
        if not isinstance(item, dict):
            raise ValueError("each style_bucket_limits entry must be a mapping")
        bucket_id = str(item.get("bucket_id", "")).strip()
        metric = str(item.get("metric", "")).strip()
        operator = str(item.get("operator", "")).strip()
        raw_threshold = item.get("threshold")
        raw_max_weight = item.get("max_weight")
        if (
            raw_threshold is None
            or raw_max_weight is None
            or isinstance(raw_threshold, bool)
            or isinstance(raw_max_weight, bool)
        ):
            raise ValueError(f"style bucket {bucket_id!r} requires numeric threshold and max_weight")
        limits.append(
            StyleBucketLimit(
                bucket_id=bucket_id,
                metric=metric,
                operator=operator,
                threshold=float(raw_threshold),
                max_weight=float(raw_max_weight),
            )
        )
    return tuple(limits)


def config_payload(config: RunConfig) -> dict[str, Any]:
    """Return the canonical JSON-compatible identity of a runtime config."""
    payload = asdict(config)
    payload["output_root"] = str(config.output_root)
    payload["schema_version"] = "runtime_config/2.0"
    payload.pop("extra", None)
    if not config.portfolio_risk.style_bucket_limits:
        payload["portfolio_risk"].pop("style_bucket_limits", None)
    return payload


def config_sha256(config: RunConfig) -> str:
    payload = config_payload(config)
    payload.pop("output_root", None)
    data = payload.get("data")
    if isinstance(data, dict):
        data = dict(data)
        data.pop("root", None)
        payload["data"] = data
    serialized = json.dumps(
        payload, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def override_config(config: RunConfig, **changes: Any) -> RunConfig:
    """Apply supported top-level request overrides and validate the result."""
    updated = replace(config, **changes)
    validate_config(updated)
    return updated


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
    invalid_states = sorted({item.run_state for item in config.allocations if item.run_state is not None} - {
        "ACTIVE", "SHADOW", "DATA_BLOCKED", "ERROR_BLOCKED", "REJECTED",
        "SUPERSEDED", "ARCHIVED",
    })
    if invalid_states:
        raise ValueError(f"unsupported strategy run_state values: {', '.join(invalid_states)}")
    if config.sleeve_mode == "portfolio":
        active_sum = sum(item.allocation for item in config.allocations if item.participates_in_portfolio)
        if active_sum > 1.000001:
            raise ValueError(f"portfolio allocations must sum to at most one (got {active_sum:.6f})")
    if not math.isfinite(config.capital_base_cny) or config.capital_base_cny <= 0:
        raise ValueError("capital_base_cny must be finite and positive")
    risk_values = [config.portfolio_risk.max_total_weight, config.portfolio_risk.max_single_name_weight]
    if config.portfolio_risk.max_industry_weight is not None:
        risk_values.append(config.portfolio_risk.max_industry_weight)
    if any(not math.isfinite(value) or value <= 0 or value > 1 for value in risk_values):
        raise ValueError("portfolio risk limits must be finite and in (0, 1]")
    seen_buckets: set[str] = set()
    for limit in config.portfolio_risk.style_bucket_limits:
        if not limit.bucket_id or limit.bucket_id in seen_buckets:
            raise ValueError(f"style_bucket_limits requires unique non-empty bucket_id: {limit.bucket_id!r}")
        seen_buckets.add(limit.bucket_id)
        if limit.metric not in _ALLOWED_STYLE_BUCKET_METRICS:
            raise ValueError(f"unsupported style bucket metric: {limit.metric!r}")
        if limit.operator not in _ALLOWED_STYLE_BUCKET_OPERATORS:
            raise ValueError(f"unsupported style bucket operator: {limit.operator!r}")
        if not math.isfinite(limit.threshold):
            raise ValueError(f"style bucket threshold must be finite for {limit.bucket_id!r}")
        if not math.isfinite(limit.max_weight) or limit.max_weight <= 0 or limit.max_weight > 1:
            raise ValueError(f"style bucket max_weight must be in (0, 1] for {limit.bucket_id!r}")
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
        not math.isfinite(s.min_commission_cny) or s.min_commission_cny < 0
        for s in config.scenarios
    ):
        raise ValueError("min_commission_cny must be finite and non-negative")
    for notional_name, notional_val in (
        ("min_position_notional_cny", config.portfolio_risk.min_position_notional_cny),
        ("min_order_notional_cny", config.portfolio_risk.min_order_notional_cny),
    ):
        if notional_val is not None and (not math.isfinite(notional_val) or notional_val < 0):
            raise ValueError(f"{notional_name} must be finite and non-negative")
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
