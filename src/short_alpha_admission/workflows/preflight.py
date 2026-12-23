"""Run-before-run admission checks.

This module deliberately contains only cheap, deterministic checks.  It does
not run a full strategy or produce a business decision; a strategy can still
be rejected by the post-run review stage.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

import pandas as pd

from short_alpha_admission.contracts.status import PreflightStatus
from short_alpha_admission.plugins.discovery import CORE_PLUGIN_API_VERSION


@dataclass(frozen=True)
class PreflightIssue:
    code: str
    message: str
    severity: str = "BLOCK"

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message, "severity": self.severity}


@dataclass(frozen=True)
class PreflightReport:
    request_id: str
    strategy_ids: tuple[str, ...]
    checked_at: str
    checks: Mapping[str, str]
    warnings: tuple[PreflightIssue, ...]
    blocking_reasons: tuple[PreflightIssue, ...]
    preflight_status: str

    @property
    def ready(self) -> bool:
        return self.preflight_status == PreflightStatus.READY.value

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "preflight_report/1.0",
            "request_id": self.request_id,
            "checked_at": self.checked_at,
            "strategy_ids": list(self.strategy_ids),
            "checks": dict(self.checks),
            "warnings": [item.to_dict() for item in self.warnings],
            "blocking_reasons": [item.to_dict() for item in self.blocking_reasons],
            "preflight_status": self.preflight_status,
        }


def _issue(code: str, message: str, *, severity: str = "BLOCK") -> PreflightIssue:
    return PreflightIssue(code=code, message=message, severity=severity)


def _screening_issues(screening: Mapping[str, Any] | None) -> tuple[list[PreflightIssue], list[PreflightIssue]]:
    if not screening:
        return [], []
    status = str(screening.get("status", "NOT_RUN")).upper()
    if status in {"PASS", "READY", "NOT_RUN", "SKIPPED"}:
        return [], []
    if status in {"WARN", "WARNING"}:
        return [], [_issue(
            "SCREENING_WARNING",
            str(screening.get("reason", "screening completed with a warning")),
            severity="WARN",
        )]
    return [_issue(
        "SCREENING_GATE_FAILED",
        str(screening.get("reason", "screening gate failed")),
    )], []


def execute_screening(
    *,
    root: Path,
    specs: Iterable[Any],
    provider: Any,
    settings: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Run an optional fixed-period, low-cost strategy screen.

    The result is calculated here; a caller-supplied ``status`` is ignored so
    configuration cannot declare itself PASS.  Screening builds signals over a
    predeclared short interval and optionally measures a rough close-to-close
    forward return.  It never creates a formal Review decision.
    """
    if not settings or not bool(settings.get("enabled", False)):
        return {"status": "NOT_RUN", "reason": "screening_disabled"}
    start = str(settings.get("start", ""))[:10]
    end = str(settings.get("end", ""))[:10]
    if not start or not end or start > end:
        return {"status": "FAIL", "reason": "screening_requires_fixed_start_and_end"}

    from short_alpha_admission.contracts.signals import validate_signals
    from short_alpha_admission.market_data.contracts import DataRequest

    rows: list[dict[str, Any]] = []
    returns: list[float] = []
    try:
        for spec in specs:
            if bool(getattr(spec, "uses_market_data_provider", False)):
                signals, _observations = spec.builder(
                    Path(root), start, end, data_provider=provider,
                )
            else:
                signals, _observations = spec.builder(Path(root), start, end)
            signals = signals.copy()
            if not signals.empty:
                validate_signals(signals)
            signal_days = int(signals["signal_date"].nunique()) if "signal_date" in signals else 0
            row = {
                "strategy_id": str(spec.strategy_id),
                "signal_count": int(len(signals)),
                "signal_days": signal_days,
                "mean_forward_return": None,
            }
            if not signals.empty and {"signal_date", "stock_code"}.issubset(signals):
                codes = signals["stock_code"].dropna().astype(str).unique().tolist()
                prices = provider.read(
                    "stock_daily", DataRequest.build(start=start, end=end, stock_codes=codes),
                ).copy()
                if not prices.empty and {"trade_date", "stock_code", "close"}.issubset(prices):
                    prices["trade_date"] = pd.to_datetime(prices["trade_date"], errors="coerce")
                    prices["close"] = pd.to_numeric(prices["close"], errors="coerce")
                    prices = prices.sort_values(["stock_code", "trade_date"])
                    hold_days = max(1, int(getattr(spec, "hold_days", 1)))
                    prices["screen_forward_return"] = prices.groupby("stock_code")["close"].transform(
                        lambda values, _hd=hold_days: values.shift(-_hd) / values - 1.0
                    )
                    signal_keys = signals[["signal_date", "stock_code"]].copy()
                    signal_keys["signal_date"] = pd.to_datetime(signal_keys["signal_date"], errors="coerce")
                    measured = signal_keys.merge(
                        prices[["trade_date", "stock_code", "screen_forward_return"]],
                        left_on=["signal_date", "stock_code"],
                        right_on=["trade_date", "stock_code"],
                        how="left",
                    )["screen_forward_return"].dropna()
                    if not measured.empty:
                        row["mean_forward_return"] = float(measured.mean())
                        returns.extend(float(value) for value in measured)
            rows.append(row)
    except ModuleNotFoundError:
        raise
    except Exception as exc:
        return {
            "status": "FAIL",
            "reason": f"screening_execution_failed:{type(exc).__name__}:{exc}",
            "period": {"start": start, "end": end},
            "metrics": rows,
        }

    total_signals = sum(int(row["signal_count"]) for row in rows)
    total_days = sum(int(row["signal_days"]) for row in rows)
    aggregate_return = float(pd.Series(returns).mean()) if returns else None
    thresholds = dict(settings.get("thresholds") or {})
    failures: list[str] = []
    if total_signals < int(thresholds.get("min_signal_count", 1)):
        failures.append("signal_count_below_minimum")
    if total_days < int(thresholds.get("min_signal_days", 1)):
        failures.append("signal_days_below_minimum")
    if "min_mean_forward_return" in thresholds:
        minimum = float(thresholds["min_mean_forward_return"])
        if aggregate_return is None or aggregate_return < minimum:
            failures.append("mean_forward_return_below_minimum")
    return {
        "status": "FAIL" if failures else "PASS",
        "pit_warning": "optional_screening_uses_non_pit_close_to_close_forward_return_for_diagnostic_only",
        "reason": ";".join(failures) if failures else "screening_thresholds_passed",
        "period": {"start": start, "end": end},
        "thresholds": thresholds,
        "aggregate": {
            "signal_count": total_signals,
            "signal_days": total_days,
            "mean_forward_return": aggregate_return,
        },
        "metrics": rows,
    }


def evaluate_preflight(
    *,
    request_id: str,
    strategy_ids: Iterable[str],
    specs: Iterable[Any],
    cards: Iterable[Any],
    config: Any,
    snapshots: Iterable[Any] = (),
    provider: Any = None,
    screening: Mapping[str, Any] | None = None,
    checked_at: str,
) -> PreflightReport:
    """Evaluate the deterministic checks required before a formal Run.

    The function accepts duck-typed specs/cards/snapshots so the stable core
    does not depend on a concrete extension implementation.
    """
    selected = tuple(str(value) for value in strategy_ids)
    specs_list = list(specs)
    cards_list = list(cards)
    blocking: list[PreflightIssue] = []
    warnings: list[PreflightIssue] = []
    checks: dict[str, str] = {}

    plugin_versions = {
        str(getattr(spec, "plugin_api_version", ""))
        for spec in specs_list
    }
    if provider is not None:
        plugin_versions.add(str(getattr(provider, "plugin_api_version", "")))
    incompatible = sorted(version for version in plugin_versions if version != CORE_PLUGIN_API_VERSION)
    if incompatible:
        blocking.append(_issue(
            "PLUGIN_API_INCOMPATIBLE",
            f"plugin API versions {incompatible!r} do not match core API {CORE_PLUGIN_API_VERSION}",
        ))
        checks["plugin_api"] = "BLOCK"
    else:
        checks["plugin_api"] = "PASS"

    if not selected:
        blocking.append(_issue("NO_STRATEGIES", "no strategy was selected for this request"))
        checks["strategy_selection"] = "BLOCK"
    elif len(selected) != len(set(selected)):
        blocking.append(_issue("DUPLICATE_STRATEGY_ID", "strategy IDs must be unique"))
        checks["strategy_selection"] = "BLOCK"
    else:
        checks["strategy_selection"] = "PASS"

    spec_ids = [str(getattr(spec, "strategy_id", "")) for spec in specs_list]
    if spec_ids != list(selected):
        blocking.append(_issue(
            "REGISTRY_SELECTION_MISMATCH",
            f"registry returned {spec_ids!r} for requested {list(selected)!r}",
        ))
        checks["registry"] = "BLOCK"
    else:
        checks["registry"] = "PASS"

    missing_cards = [
        str(getattr(card, "path", ""))
        for card in cards_list
        if not Path(getattr(card, "path", "")).is_file()
    ]
    if len(cards_list) != len(selected) or missing_cards:
        blocking.append(_issue(
            "CARD_MISSING",
            "strategy card count/path does not match the selected registry entries"
            + (f": {missing_cards!r}" if missing_cards else ""),
        ))
        checks["strategy_cards"] = "BLOCK"
    else:
        checks["strategy_cards"] = "PASS"

    config_ids = {str(getattr(item, "strategy_id", "")) for item in getattr(config, "allocations", ())}
    if config_ids and not set(selected).issubset(config_ids):
        missing = sorted(set(selected) - config_ids)
        blocking.append(_issue(
            "CONFIG_STRATEGY_MISSING",
            f"selected strategies are absent from the resolved profile: {missing}",
        ))
        checks["resolved_config"] = "BLOCK"
    else:
        checks["resolved_config"] = "PASS"

    snapshot_list = list(snapshots)
    blocked_sources = [
        str(getattr(item, "logical_name", "unknown"))
        for item in snapshot_list
        if str(getattr(item, "status", "")).upper() == "BLOCK"
    ]
    warned_sources = [
        str(getattr(item, "logical_name", "unknown"))
        for item in snapshot_list
        if str(getattr(item, "status", "")).upper() == "WARN"
    ]
    if blocked_sources:
        blocking.append(_issue(
            "DATA_BLOCKED",
            f"required data sources are blocked: {blocked_sources}",
        ))
        checks["data_snapshot"] = "BLOCK"
    else:
        checks["data_snapshot"] = "PASS"
    if warned_sources:
        warnings.append(_issue(
            "DATA_WARNING",
            f"data sources have warnings: {warned_sources}",
            severity="WARN",
        ))

    screening_blocking, screening_warnings = _screening_issues(screening)
    blocking.extend(screening_blocking)
    warnings.extend(screening_warnings)
    checks["screening"] = str((screening or {}).get("status", "NOT_RUN")).upper()

    return PreflightReport(
        request_id=str(request_id),
        strategy_ids=selected,
        checked_at=str(checked_at),
        checks=checks,
        warnings=tuple(warnings),
        blocking_reasons=tuple(blocking),
        preflight_status=(
            PreflightStatus.READY.value
            if not blocking else PreflightStatus.BLOCKED.value
        ),
    )


__all__ = ["PreflightIssue", "PreflightReport", "evaluate_preflight", "execute_screening"]
