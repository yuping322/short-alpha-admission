from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AnalysisV2Info:
    package_version: str
    api_version: str


class OptionalDependencyMissing(RuntimeError):
    pass


def contract_info() -> AnalysisV2Info:
    """Read the pinned public contract without importing analysis_v2 internals."""
    try:
        from analysis_v2.integrations.short_alpha import get_contract_info
    except ModuleNotFoundError as exc:
        if exc.name != "analysis_v2":
            raise
        raise OptionalDependencyMissing("pinned analysis_v2 wheel is not installed") from exc
    info = get_contract_info()
    return AnalysisV2Info(info.package_version, info.api_version)


def optional_contract_info() -> AnalysisV2Info | None:
    try:
        return contract_info()
    except OptionalDependencyMissing:
        return None


def calculate_metrics(values):
    """Use only the pinned public API for shared metric calculation."""
    try:
        from analysis_v2.integrations.short_alpha import calculate_metrics as api_calculate_metrics
    except ModuleNotFoundError as exc:
        if exc.name != "analysis_v2":
            raise
        raise OptionalDependencyMissing("pinned analysis_v2 wheel is not installed") from exc
    return api_calculate_metrics(values)


def optional_calculate_metrics(values):
    try:
        return calculate_metrics(values)
    except OptionalDependencyMissing:
        return None
