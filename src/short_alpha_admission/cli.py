from __future__ import annotations

"""Console entry point for the admission runtime.

Versioned configuration and Strategy Cards are loaded from the installed
extension package. Mutable data and run state live under the explicit project
root (or their dedicated environment overrides).
"""

import argparse
import os
import sys
from pathlib import Path

from short_alpha_admission import __version__
from short_alpha_admission.plugins.commands import command_names, run_command


def _default_project_root() -> Path:
    configured = os.environ.get("SAA_PROJECT_ROOT")
    return Path(configured).expanduser() if configured else Path.cwd()


def _normalize_global_args(argv: list[str]) -> list[str]:
    """Move global options before the command so argparse sees one grammar.

    Users commonly place ``--project-root`` after the command, while the
    command modules quite correctly only parse their own arguments.  Keeping
    this normalization in the one top-level parser avoids duplicating a
    global option across every plugin command and rejects ambiguous repeats.
    """
    project_root: str | None = None
    remainder: list[str] = []
    index = 0
    while index < len(argv):
        token = argv[index]
        value: str | None = None
        if token == "--project-root":
            if index + 1 >= len(argv):
                remainder.append(token)
            else:
                value = argv[index + 1]
                index += 1
        elif token.startswith("--project-root="):
            value = token.partition("=")[2]
        if value is None:
            remainder.append(token)
        elif project_root is not None:
            raise ValueError("--project-root may be specified only once")
        else:
            project_root = value
        index += 1
    if project_root is None:
        return remainder
    return ["--project-root", project_root, *remainder]


def main() -> int:
    raw_argv = sys.argv[1:]
    parser = argparse.ArgumentParser(
        description="Short Alpha Admission operational CLI",
        epilog="Use --project-root for a cloned short-alpha-admission repository.",
        add_help=False,
    )
    parser.add_argument("-h", "--help", action="store_true", help="show this help message and exit")
    parser.add_argument("--project-root", type=Path, default=_default_project_root())
    parser.add_argument(
        "--version",
        action="version",
        version=f"short-alpha-admission {__version__}",
    )
    parser.add_argument("command", choices=command_names(), nargs="?")
    try:
        normalized_argv = _normalize_global_args(raw_argv)
    except ValueError as exc:
        parser.error(str(exc))
    args, remainder = parser.parse_known_args(normalized_argv)
    if args.command is None:
        parser.print_help()
        return 0

    project_root = args.project_root.resolve()
    if not project_root.is_dir():
        parser.error(f"project root is missing: {project_root}")
    os.environ["SAA_PROJECT_ROOT"] = str(project_root)
    # Keep help useful after a command as well.  The top-level parser uses a
    # boolean flag so it can dispatch to plugin commands, but argparse removes
    # that flag from ``remainder`` wherever it appears.  Put it back after the
    # selected command when the user asked for nested help, e.g.
    # ``review build --help`` or ``data-refresh gdhs --help``.
    if args.help:
        command_index = next(
            (index for index, token in enumerate(raw_argv) if token == args.command),
            len(raw_argv),
        )
        help_after_command = any(
            token in {"-h", "--help"} for token in raw_argv[command_index + 1:]
        )
        if help_after_command:
            remainder.append("--help")
        else:
            remainder.insert(0, "--help")
    return run_command(args.command, remainder)
