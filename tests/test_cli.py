from __future__ import annotations

import json
from pathlib import Path

import pytest

from short_alpha_admission import __version__
from short_alpha_admission.cli import main
from short_alpha_admission.commands.paper import _session_exit_code
from short_alpha_admission.plugins.commands import BUILTIN_COMMANDS, command_entry_points
from short_alpha_admission.workflows.admission import exit_code_for_run


def test_cli_version_uses_package_version(monkeypatch, capsys) -> None:
    monkeypatch.setattr("sys.argv", ["short-alpha-admission", "--version"])
    with pytest.raises(SystemExit) as exc_info:
        main()
    assert exc_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"short-alpha-admission {__version__}"


def test_cli_exposes_supported_commands() -> None:
    expected = {"daily", "admission", "data-refresh", "paper", "review", "etf"}
    assert set(command_entry_points()) == expected
    assert set(BUILTIN_COMMANDS) == expected


@pytest.mark.parametrize("command", ["run", "legacy-run", "ops", "tools"])
def test_removed_commands_are_rejected(command, monkeypatch, capsys) -> None:
    monkeypatch.setattr("sys.argv", ["short-alpha-admission", command])
    with pytest.raises(SystemExit) as exc_info:
        main()
    assert exc_info.value.code == 2
    assert "unsupported command" in capsys.readouterr().err


def test_cli_dispatches_without_public_project_root(monkeypatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr("sys.argv", ["short-alpha-admission", "paper", "--plan"])
    monkeypatch.setattr(
        "short_alpha_admission.cli.run_command",
        lambda name, argv: calls.append([name, *argv]) or 7,
    )
    assert main() == 7
    assert calls == [["paper", "--plan"]]


def test_project_root_is_not_a_public_global_option(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.setattr(
        "sys.argv", ["short-alpha-admission", "--project-root", str(tmp_path), "daily"],
    )
    with pytest.raises(SystemExit) as exc_info:
        main()
    assert exc_info.value.code == 2
    assert "unsupported global option" in capsys.readouterr().err


@pytest.mark.parametrize(("command", "removed"), [
    ("paper", "--paper-init"),
    ("review", "build"),
    ("data-refresh", "refresh"),
    ("admission", "--weights"),
])
def test_old_command_grammars_are_rejected(command, removed, monkeypatch) -> None:
    monkeypatch.setattr("sys.argv", ["short-alpha-admission", command, removed])
    with pytest.raises(SystemExit) as exc_info:
        main()
    assert exc_info.value.code == 2


@pytest.mark.parametrize(("status", "expected"), [
    ("COMPLETE", 0), ("PARTIAL", 3), ("FAILED", 3),
])
def test_paper_session_exit_code(tmp_path: Path, status: str, expected: int) -> None:
    (tmp_path / "manifest.json").write_text(json.dumps({"status": status}), encoding="utf-8")
    assert _session_exit_code(tmp_path) == expected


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
def test_stage_receipt_controls_admission_exit_code(
    tmp_path: Path, preflight: str, run: str | None, review: str | None, expected: int,
) -> None:
    (tmp_path / "manifest.json").write_text(json.dumps({
        "preflight_status": preflight, "run_status": run, "review_decision": review,
    }), encoding="utf-8")
    assert exit_code_for_run(tmp_path) == expected
