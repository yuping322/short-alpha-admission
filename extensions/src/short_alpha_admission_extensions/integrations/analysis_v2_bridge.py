from __future__ import annotations

from dataclasses import dataclass
import math
from types import SimpleNamespace
from typing import Any

EXPECTED_PACKAGE_VERSION = "2.0.1"
EXPECTED_API_VERSION = "1.0"


@dataclass(frozen=True)
class AnalysisV2Info:
    package_version: str
    api_version: str


class OptionalDependencyMissing(RuntimeError):
    pass


def _sanitize_metric_value(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def contract_info() -> AnalysisV2Info:
    """Read the pinned public contract without importing analysis_v2 internals."""
    try:
        from analysis_v2.integrations.short_alpha import get_contract_info
    except ModuleNotFoundError as exc:
        raise OptionalDependencyMissing(
            f"pinned analysis_v2 dependency unavailable: {exc.name}"
        ) from exc
    info = get_contract_info()
    if (
        str(info.package_version) != EXPECTED_PACKAGE_VERSION
        or str(info.api_version) != EXPECTED_API_VERSION
    ):
        raise RuntimeError(
            f"analysis_v2 contract drift: got package={info.package_version!r} "
            f"api={info.api_version!r}, expected package={EXPECTED_PACKAGE_VERSION!r} "
            f"api={EXPECTED_API_VERSION!r}"
        )
    return AnalysisV2Info(info.package_version, info.api_version)


def optional_contract_info() -> AnalysisV2Info | None:
    try:
        return contract_info()
    except OptionalDependencyMissing:
        return None


def calculate_metrics(values, *, risk_free_rate: float = 0.0):
    """Use only the pinned public API for shared metric calculation."""
    contract_info()
    try:
        from analysis_v2.integrations.short_alpha import calculate_metrics as api_calculate_metrics
    except ModuleNotFoundError as exc:
        raise OptionalDependencyMissing(
            f"pinned analysis_v2 dependency unavailable: {exc.name}"
        ) from exc
    raw = api_calculate_metrics(values, risk_free_rate=risk_free_rate)
    payload = {
        key: _sanitize_metric_value(val)
        for key, val in vars(raw).items()
        if not key.startswith("_")
    }
    return SimpleNamespace(**payload)


def optional_calculate_metrics(values, *, risk_free_rate: float = 0.0):
    try:
        return calculate_metrics(values, risk_free_rate=risk_free_rate)
    except OptionalDependencyMissing:
        return None
