#!/usr/bin/env python3
from __future__ import annotations

"""Run one command with a wall-clock timeout and process-group cleanup."""

import argparse
import os
import signal
import subprocess
import sys
from collections.abc import Sequence


TIMEOUT_EXIT_CODE = 124


def run_with_timeout(
    command: Sequence[str],
    *,
    timeout_seconds: float,
    terminate_grace_seconds: float = 10.0,
) -> int:
    if not command:
        raise ValueError("command must not be empty")
    process = subprocess.Popen(list(command), start_new_session=True)
    try:
        return process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        print(
            f"command timed out after {timeout_seconds:g}s: {' '.join(command)}",
            file=sys.stderr,
            flush=True,
        )
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=terminate_grace_seconds)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        return TIMEOUT_EXIT_CODE
    except BaseException:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", required=True, type=float, dest="timeout_seconds")
    parser.add_argument("--terminate-grace", type=float, default=10.0)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if args.timeout_seconds <= 0 or args.terminate_grace <= 0:
        parser.error("timeout values must be positive")
    if not command:
        parser.error("a command is required after --")
    return run_with_timeout(
        command,
        timeout_seconds=args.timeout_seconds,
        terminate_grace_seconds=args.terminate_grace,
    )


if __name__ == "__main__":
    raise SystemExit(main())
