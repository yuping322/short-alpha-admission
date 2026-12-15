from __future__ import annotations

from importlib.metadata import EntryPoint
from typing import Callable

from .discovery import discover, load


BUILTIN_COMMANDS = {
    "daily": "short_alpha_admission.commands.daily:main",
    "admission": "short_alpha_admission.commands.admission:main",
    "data-refresh": "short_alpha_admission.commands.data_refresh:main",
    "paper": "short_alpha_admission.commands.paper:main",
    "etf": "short_alpha_admission.commands.etf:main",
    "review": "short_alpha_admission.commands.review:main",
}
COMMAND_GROUP = "short_alpha_admission.commands"


def command_entry_points() -> dict[str, EntryPoint]:
    entries = {
        name: EntryPoint(name=name, value=value, group=COMMAND_GROUP)
        for name, value in BUILTIN_COMMANDS.items()
    }
    for entry in discover(COMMAND_GROUP):
        if entry.name in entries:
            raise RuntimeError(f"CLI command plugin cannot shadow existing command: {entry.name}")
        entries[entry.name] = entry
    return entries


def command_names() -> tuple[str, ...]:
    return tuple(sorted(command_entry_points()))


def run_command(name: str, argv: list[str]) -> int:
    try:
        entry = command_entry_points()[name]
    except KeyError as exc:
        raise RuntimeError(f"CLI command is not installed: {name}") from exc
    command: Callable[[list[str] | None], int] = load(entry)
    if not callable(command):
        raise TypeError(f"CLI entry point is not callable: {entry.value}")
    return int(command(argv))


__all__ = ["BUILTIN_COMMANDS", "command_entry_points", "command_names", "run_command"]
