from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pandas as pd

from short_alpha_admission.paper import estimate_model_return
from short_alpha_admission.runner import _legacy_diff


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_legacy_diff_uses_its_explicit_project_root(tmp_path: Path) -> None:
    _legacy_diff(
        tmp_path,
        tmp_path,
        pd.DataFrame(columns=["signal_date", "stock_code"]),
        "e5c",
    )


def test_estimate_model_return_does_not_require_an_implicit_import() -> None:
    assert estimate_model_return(0.1, 10.0, 10.1) > 0


def test_locked_analysis_v2_artifact_verifier_uses_project_local_wheel() -> None:
    result = subprocess.run(
        [sys.executable, "dependency/verify_analysis_v2.py", "--hash-only"],
        cwd=PROJECT_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert '"status": "ok"' in result.stdout
