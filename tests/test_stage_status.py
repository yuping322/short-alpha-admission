from __future__ import annotations

import pytest

from short_alpha_admission.contracts.status import derive_overall_status, validate_stage_state


@pytest.mark.parametrize(
    ("preflight", "run", "review", "overall"),
    [
        ("BLOCKED", None, None, "BLOCKED"),
        ("READY", "FAILED", None, "FAILED"),
        ("READY", "SUCCEEDED", "OK", "OK"),
        ("READY", "SUCCEEDED", "REJECT", "REJECT"),
        ("READY", "SUCCEEDED", "NO_DECISION", "NO_DECISION"),
    ],
)
def test_all_documented_terminal_states_are_valid(preflight, run, review, overall) -> None:
    validate_stage_state(preflight, run, review, allow_in_progress=False)
    assert derive_overall_status(preflight, run, review) == overall


def test_intermediate_states_do_not_fabricate_no_decision() -> None:
    validate_stage_state("READY", None, None, allow_in_progress=True)
    assert derive_overall_status("READY", None, None) == "READY"
    validate_stage_state("READY", "SUCCEEDED", None, allow_in_progress=True)
    assert derive_overall_status("READY", "SUCCEEDED", None) == "SUCCEEDED"


@pytest.mark.parametrize(
    ("preflight", "run", "review"),
    [
        ("BLOCKED", "SUCCEEDED", None),
        ("READY", "FAILED", "OK"),
        ("READY", None, "REJECT"),
        ("READY", "SUCCEEDED", None),
    ],
)
def test_impossible_or_incomplete_terminal_states_are_rejected(preflight, run, review) -> None:
    with pytest.raises(ValueError):
        validate_stage_state(preflight, run, review, allow_in_progress=False)
