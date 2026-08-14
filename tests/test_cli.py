from __future__ import annotations

import pytest
from pathlib import Path
import json

from short_alpha_admission import __version__
from short_alpha_admission.cli import main
from short_alpha_admission.commands.paper import (
    _resolve_history_start,
    _session_exit_code,
    main as paper_main,
)
from short_alpha_admission.plugins.commands import BUILTIN_COMMANDS, command_entry_points
from short_alpha_admission.workflows.admission import exit_code_for_run


def test_cli_version_uses_package_version(monkeypatch, capsys) -> None:
    monkeypatch.setattr("sys.argv", ["short-alpha-admission", "--version"])

    with pytest.raises(SystemExit) as exc_info:
        main()

    assert exc_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"short-alpha-admission {__version__}"


def test_cli_exposes_only_canonical_entry_points() -> None:
    commands = command_entry_points()
    assert "legacy-run" not in commands
    assert set(commands) == {"run", "paper", "review", "data-refresh"}
    assert set(BUILTIN_COMMANDS) == {"run", "paper", "review"}
    assert commands["data-refresh"].value == (
        "short_alpha_admission_extensions.commands.data_refresh:main"
    )


def test_cli_dispatches_to_installed_command_module_without_root_script(
    tmp_path: Path, monkeypatch,
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(
        "sys.argv",
        ["short-alpha-admission", "--project-root", str(tmp_path), "paper", "--check-only"],
    )
    monkeypatch.setattr(
        "short_alpha_admission.cli.run_command",
        lambda name, argv: calls.append([name, *argv]) or 7,
    )

    assert main() == 7
    assert calls == [["paper", "--check-only"]]


def test_cli_accepts_project_root_after_the_command(monkeypatch, tmp_path: Path) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(
        "sys.argv",
        ["short-alpha-admission", "paper", "--project-root", str(tmp_path), "--check-only"],
    )
    monkeypatch.setattr(
        "short_alpha_admission.cli.run_command",
        lambda name, argv: calls.append([name, *argv]) or 0,
    )

    assert main() == 0
    assert calls == [["paper", "--check-only"]]


@pytest.mark.parametrize(
    "argv",
    [
        ["short-alpha-admission", "review", "build", "--help"],
        ["short-alpha-admission", "review", "baseline", "register", "--help"],
        ["short-alpha-admission", "data-refresh", "gdhs", "--help"],
    ],
)
def test_cli_forwards_nested_help_to_selected_command(argv, monkeypatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr("sys.argv", argv)
    monkeypatch.setattr(
        "short_alpha_admission.cli.run_command",
        lambda name, command_argv: calls.append([name, *command_argv]) or 0,
    )

    assert main() == 0
    assert calls == [[argv[1], *argv[2:]]]


def test_cli_does_not_mask_internal_module_import_errors(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        "sys.argv", ["short-alpha-admission", "--project-root", str(tmp_path), "paper"],
    )

    def broken(_name: str, _argv: list[str]) -> int:
        raise ModuleNotFoundError("internal import failed", name="internal_bug")

    monkeypatch.setattr("short_alpha_admission.cli.run_command", broken)
    with pytest.raises(ModuleNotFoundError, match="internal import failed"):
        main()


def test_paper_refresh_release_uses_the_selected_profile(tmp_path: Path, monkeypatch) -> None:
    profile = tmp_path / "selected-profile.yaml"
    calls: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(
        "short_alpha_admission.commands.paper.run_command",
        lambda name, argv: calls.append((name, argv)) or 9,
    )

    result = paper_main([
        "--refresh-release",
        "--trade-date", "2026-08-06",
        "--profile", str(profile),
    ])

    assert result == 9
    assert calls == [(
        "data-refresh",
        [
            "backfill", "--trade-date", "2026-08-06", "--with-extended",
            "--profile", str(profile), "--resume",
        ],
    )]


def test_paper_session_inherits_frozen_book_history_start(tmp_path: Path) -> None:
    (tmp_path / "book_config.json").write_text(
        json.dumps({"history_start": "2026-06-18"}), encoding="utf-8",
    )

    assert _resolve_history_start(tmp_path, None) == "2026-06-18"
    assert _resolve_history_start(tmp_path, "2026-07-01") == "2026-07-01"


@pytest.mark.parametrize(("status", "expected"), [("COMPLETE", 0), ("PARTIAL", 3), ("FAILED", 3)])
def test_paper_session_exit_code_fails_on_incomplete_active_session(
    tmp_path: Path, status: str, expected: int,
) -> None:
    (tmp_path / "manifest.json").write_text(
        json.dumps({"status": status}), encoding="utf-8",
    )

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
def test_stage_receipt_controls_cli_exit_code(
    tmp_path: Path, preflight: str, run: str | None, review: str | None, expected: int,
) -> None:
    (tmp_path / "manifest.json").write_text(json.dumps({
        "preflight_status": preflight,
        "run_status": run,
        "review_decision": review,
    }), encoding="utf-8")
    assert exit_code_for_run(tmp_path) == expected
