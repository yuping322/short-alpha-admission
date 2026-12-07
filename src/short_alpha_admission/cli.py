from __future__ import annotations

"""The deliberately small public command surface."""

import argparse
import sys

from short_alpha_admission import __version__
from short_alpha_admission.plugins.commands import command_names, run_command


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="short-alpha-admission",
        description="Short Alpha Admission daily runtime",
        epilog="commands: daily, admission, data-refresh, paper, review, etf",
    )
    parser.add_argument(
        "--version", action="version", version=f"short-alpha-admission {__version__}",
    )
    parser.add_argument("command", nargs="?", choices=command_names())
    return parser


def main() -> int:
    argv = sys.argv[1:]
    parser = _parser()
    if not argv:
        parser.print_help()
        return 0
    if argv[0] in {"-h", "--help", "--version"}:
        parser.parse_args(argv)
        return 0
    if argv[0].startswith("-"):
        parser.error(f"unsupported global option: {argv[0]}")
    command = argv[0]
    if command not in command_names():
        parser.error(f"unsupported command: {command}")
    return run_command(command, argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
