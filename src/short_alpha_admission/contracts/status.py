from __future__ import annotations

from enum import Enum

try:  # Python 3.11+
    from enum import StrEnum as _StrEnum
except ImportError:  # Python 3.10/3.9 compatibility for the current project env
    class _StrEnum(str, Enum):  # type: ignore[no-redef]
        pass


class PreflightStatus(_StrEnum):
    READY = "READY"
    BLOCKED = "BLOCKED"


class RunStatus(_StrEnum):
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class ReviewDecision(_StrEnum):
    OK = "OK"
    REJECT = "REJECT"
    NO_DECISION = "NO_DECISION"


def validate_stage_state(
    preflight_status: PreflightStatus | str,
    run_status: RunStatus | str | None,
    review_decision: ReviewDecision | str | None,
    *,
    allow_in_progress: bool = True,
) -> None:
    """Reject impossible combinations of the three independent stages."""
    preflight_value = getattr(preflight_status, "value", preflight_status)
    run_value = getattr(run_status, "value", run_status)
    review_value = getattr(review_decision, "value", review_decision)
    if preflight_value not in {item.value for item in PreflightStatus}:
        raise ValueError(f"invalid preflight_status: {preflight_value!r}")
    if run_value is not None and run_value not in {item.value for item in RunStatus}:
        raise ValueError(f"invalid run_status: {run_value!r}")
    if review_value is not None and review_value not in {item.value for item in ReviewDecision}:
        raise ValueError(f"invalid review_decision: {review_value!r}")
    if preflight_value == PreflightStatus.BLOCKED.value:
        if run_value is not None or review_value is not None:
            raise ValueError("BLOCKED preflight cannot have run or review results")
        return
    if run_value == RunStatus.FAILED.value and review_value is not None:
        raise ValueError("FAILED run cannot have a review decision")
    if run_value is None and review_value is not None:
        raise ValueError("review cannot exist before the run stage")
    if not allow_in_progress:
        if run_value is None:
            raise ValueError("final stage state is incomplete: run did not finish")
        if run_value == RunStatus.SUCCEEDED.value and review_value is None:
            raise ValueError("final stage state is incomplete: review did not finish")


def derive_overall_status(
    preflight_status: PreflightStatus | str,
    run_status: RunStatus | str | None,
    review_decision: ReviewDecision | str | None,
) -> str:
    """Collapse the three stage results for dashboards without losing detail."""
    preflight_value = getattr(preflight_status, "value", preflight_status)
    run_value = getattr(run_status, "value", run_status)
    review_value = getattr(review_decision, "value", review_decision)
    if preflight_value == PreflightStatus.BLOCKED.value:
        return PreflightStatus.BLOCKED.value
    if run_value == RunStatus.FAILED.value:
        return RunStatus.FAILED.value
    if run_value is None:
        return PreflightStatus.READY.value
    if review_value is None:
        return RunStatus.SUCCEEDED.value
    return str(review_value)


def review_decision_from_admission(value: object) -> ReviewDecision:
    """Map internal admission decisions to the external lifecycle vocabulary."""
    text = str(value or "").upper()
    if text in {"PROMOTE", "OK", "APPROVED"}:
        return ReviewDecision.OK
    if text in {"REJECT", "REJECTED"}:
        return ReviewDecision.REJECT
    return ReviewDecision.NO_DECISION


__all__ = [
    "PreflightStatus", "RunStatus", "ReviewDecision", "derive_overall_status",
    "review_decision_from_admission", "validate_stage_state",
]
