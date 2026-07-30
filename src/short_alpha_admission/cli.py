from __future__ import annotations

"""Console entry point for a checked-out admission project.

The library can be installed from a wheel, while operational configuration,
strategy cards, and immutable evidence remain in a project checkout.  This
keeps runtime state out of the wheel and avoids any dependency on qsearch.
"""

import argparse
import os
import runpy
import sys
from pathlib import Path

from short_alpha_admission import __version__


COMMANDS = {
    "run": "run_multi_admission.py",
    "legacy-run": "run_admission.py",
    "paper": "run_paper.py",
    "review": "run_review.py",
    "data-refresh": "run_daily_refresh.py",
}


def _default_project_root() -> Path:
    configured = os.environ.get("SAA_PROJECT_ROOT")
    return Path(configured).expanduser() if configured else Path.cwd()


def main() -> int:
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
    parser.add_argument("command", choices=sorted(COMMANDS), nargs="?")
    args, remainder = parser.parse_known_args()
    if args.command is None:
        parser.print_help()
        return 0

    project_root = args.project_root.resolve()
    script = project_root / COMMANDS[args.command]
    if not script.is_file():
        parser.error(
            f"{script} is missing; pass --project-root pointing to a short-alpha-admission checkout"
        )
    # Keep the package-level help flag useful after a command as well.  The
    # standard argparse help action exits before parse_known_args can hand the
    # remaining arguments to the selected operational entry point.
    if args.help:
        remainder.insert(0, "--help")
    sys.argv = [str(script), *remainder]
    try:
        runpy.run_path(str(script), run_name="__main__")
    except SystemExit as exc:
        # Operational entry points conventionally terminate with
        # ``raise SystemExit(main())``.  Convert that boundary back into the
        # console-script return code instead of prematurely ending callers
        # that invoke this dispatcher from Python.
        if exc.code is None:
            return 0
        if isinstance(exc.code, int):
            return exc.code
        raise
    return 0
