from __future__ import annotations

import pytest
from pathlib import Path
import json

from short_alpha_admission import __version__
from short_alpha_admission.cli import main
from short_alpha_admission.entry.runner import exit_code_for_run


def test_cli_version_uses_package_version(monkeypatch, capsys) -> None:
    monkeypatch.setattr("sys.argv", ["short-alpha-admission", "--version"])

    with pytest.raises(SystemExit) as exc_info:
        main()

    assert exc_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"short-alpha-admission {__version__}"


@pytest.mark.parametrize(
    ("preflight", "run", "review", "expected"),
    [
        ("BLOCKED", None, None, 2),
        ("READY", "FAILED", None, 3),
        ("READY", "SUCCEEDED", "NO_DECISION", 4),
        ("READY", "SUCCEEDED", "REJECT", 0),
        ("READY", "SUCCEEDED", "OK", 0),
    ],
)
def test_stage_receipt_controls_cli_exit_code(
    tmp_path: Path, preflight: str, run: str | None, review: str | None, expected: int,
) -> None:
    (tmp_path / "manifest.json").write_text(json.dumps({
        "preflight_status": preflight,
        "run_status": run,
        "review_decision": review,
    }), encoding="utf-8")
    assert exit_code_for_run(tmp_path) == expected
