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
    )
    parser.add_argument("--project-root", type=Path, default=_default_project_root())
    parser.add_argument("--version", action="version", version="short-alpha-admission 0.1.1")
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
    sys.argv = [str(script), *remainder]
    runpy.run_path(str(script), run_name="__main__")
    return 0
