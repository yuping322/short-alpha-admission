#!/usr/bin/env python3
from __future__ import annotations

"""Daily source refresh and immutable release publication.

``refresh`` delegates to the staged unified daily refresh (including PCR and
the project-owned E5c cache), then publishes a profile-aware release only when
the shared data gate passes.
``verify`` is read-only.  ``publish-existing`` is useful after a controlled
manual recovery of an external source such as PCR or factor cache.
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
WORKSPACE = PROJECT
sys.path.insert(0, str(PROJECT / "src"))

from short_alpha_admission.data_release import publish_existing_release, verify_release


def _fetch_core(trade_date: str, only: set[str] | None = None) -> None:
    """Delegate to the single staged/validated daily-refresh implementation."""
    command = [
        sys.executable, str(PROJECT / "run_daily_refresh.py"), "refresh",
        "--trade-date", trade_date,
    ]
    if only:
        command.extend(["--only", ",".join(sorted(only))])
    else:
        command.append("--with-extended")
    result = subprocess.run(command, cwd=WORKSPACE, env=os.environ.copy(), check=False)
    if result.returncode:
        raise RuntimeError(f"unified daily refresh failed with exit code {result.returncode}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["verify", "refresh", "publish-existing"])
    parser.add_argument("--trade-date", required=True)
    parser.add_argument("--profile", default=str(PROJECT / "config" / "strategy_profiles" / "forward_paper_daily_v6.yaml"))
    parser.add_argument("--only", help="comma-separated unified-refresh datasets for recovery")
    args = parser.parse_args()
    profile = Path(args.profile)
    if args.command == "verify":
        health, _ = verify_release(WORKSPACE, PROJECT, profile, args.trade_date)
        health.to_csv(sys.stdout, index=False)
        return 2 if health.empty or health.status.eq("BLOCK").any() else 0
    if args.command == "refresh":
        only = {part.strip() for part in args.only.split(",") if part.strip()} if args.only else None
        _fetch_core(args.trade_date, only)
    release = publish_existing_release(WORKSPACE, PROJECT, profile, args.trade_date)
    manifest = json.loads((release / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("status") != "DATA_READY":
        raise RuntimeError(
            f"data release is {manifest.get('status', 'UNKNOWN')}; "
            f"see {release / 'source_status.csv'}"
        )
    print(release)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
