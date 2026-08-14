from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from short_alpha_admission.paper import estimate_model_return


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_removed_compatibility_paths_do_not_reappear() -> None:
    removed_paths = [
        "config",
        "strategy_cards",
        "extensions/resources",
        "src/short_alpha_admission/strategies",
        "src/short_alpha_admission/decision",
        "src/short_alpha_admission/data/market",
        "src/short_alpha_admission/market_data/local_tushare.py",
        "src/short_alpha_admission/control/activation.py",
        "src/short_alpha_admission/control/regime.py",
        "src/short_alpha_admission/control/rotation.py",
        "src/short_alpha_admission/data/pit_st.py",
        "src/short_alpha_admission/entry",
        "src/short_alpha_admission/runner.py",
        "src/short_alpha_admission/schema.py",
        "ops/daily_refresh.py",
        "extensions/src/short_alpha_admission_extensions/resources/strategy_cards/legacy",
        "tools/freeze_legacy_baseline.py",
        "tools/verify_legacy_baseline.py",
        "tools/migrate_output_roots.py",
    ]
    assert [path for path in removed_paths if (PROJECT_ROOT / path).exists()] == []


def test_repository_root_contains_only_canonical_entry_documents() -> None:
    assert list(PROJECT_ROOT.glob("*.py")) == []
    assert list(PROJECT_ROOT.glob("*.sh")) == []
    assert sorted(path.name for path in PROJECT_ROOT.glob("*.md")) == ["AGENTS.md", "README.md"]
    required_entrypoints = [
        "src/short_alpha_admission/commands/admission.py",
        "src/short_alpha_admission/commands/paper.py",
        "src/short_alpha_admission/commands/review.py",
        "ops/bin/daily_paper_pipeline.sh",
        "tools/data/pull_csi1000_membership.py",
        "tools/data/pull_namechange_data.py",
    ]
    assert [path for path in required_entrypoints if not (PROJECT_ROOT / path).is_file()] == []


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
