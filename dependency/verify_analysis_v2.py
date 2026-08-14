#!/usr/bin/env python3
"""Verify the locked analysis_v2 artifact and short-alpha API contract."""

from __future__ import annotations

import hashlib
import json
import argparse
import subprocess
import tempfile
import textwrap
import venv
from pathlib import Path

import yaml


PROJECT_DIR = Path(__file__).resolve().parents[1]
LOCK_PATH = PROJECT_DIR / "dependency" / "analysis_v2.lock.yaml"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--hash-only",
        action="store_true",
        help="verify the project-local locked wheel without importing its optional runtime dependencies",
    )
    args = parser.parse_args()
    lock = yaml.safe_load(LOCK_PATH.read_text())
    artifact = lock["artifact"]
    wheel = PROJECT_DIR / artifact["path"]
    actual_hash = sha256(wheel)
    if actual_hash != artifact["sha256"]:
        raise RuntimeError(
            f"analysis_v2 wheel hash mismatch: {actual_hash} != {artifact['sha256']}"
        )
    if args.hash_only:
        print(json.dumps({"status": "ok", "wheel": str(wheel), "sha256": actual_hash}, indent=2))
        return 0

    with tempfile.TemporaryDirectory(prefix="analysis_v2_verify_") as temp_dir:
        environment = Path(temp_dir) / "venv"
        venv.EnvBuilder(with_pip=True, system_site_packages=True).create(environment)
        python = environment / "bin" / "python"
        subprocess.run(
            [str(python), "-m", "pip", "install", "--no-deps", str(wheel)],
            check=True,
        )
        probe = textwrap.dedent(
            """
            import json
            import pandas as pd
            import analysis_v2
            from analysis_v2.integrations.short_alpha import calculate_metrics, get_contract_info

            info = get_contract_info()
            metrics = calculate_metrics(pd.Series([0.01, -0.02, 0.03, 0.0]), risk_free_rate=0.0)
            print(json.dumps({
                "module": analysis_v2.__file__,
                "package_version": info.package_version,
                "api_version": info.api_version,
                "smoke_total_return": metrics.total_return,
            }))
            """
        )
        completed = subprocess.run(
            [str(python), "-c", probe], check=True, text=True, capture_output=True,
        )
        result = json.loads(completed.stdout)
        expected_package = lock["reference_source"]["declared_version"]
        expected_api = lock["bridge"]["contract_version"]
        if result["package_version"] != expected_package or result["api_version"] != expected_api:
            raise RuntimeError(
                "analysis_v2 contract mismatch: "
                f"package={result['package_version']}/{expected_package}, "
                f"api={result['api_version']}/{expected_api}"
            )
        result.update({"status": "ok", "wheel": str(wheel), "sha256": actual_hash})
        print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
