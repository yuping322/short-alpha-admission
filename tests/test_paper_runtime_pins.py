"""The scheduler lives on main. Every production rehearsal uses its own code release."""
import os
from pathlib import Path
import re
import subprocess

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
LINES = {
    "daily_paper": "v0138",
    "daily_paper_v0139": "v0139",
    "daily_paper_v0140": "v0140",
    "daily_paper_v0141_b": "v0141-b",
    "daily_paper_v0142": "v0142",
    "daily_paper_v0143": "v0143-b",
    "daily_paper_atk_v0100": "atk-v0100",
    "daily_paper_atk_v0201": "atk-v0201",
    "daily_paper_spear_v0100": "spear-v0100",
    "daily_paper_spear_v0200": "spear-v0200",
    "daily_paper_spear_v0300": "spear-v0300",
    "c2_premarket_gapguard": "c2",
}


def _reusable_job() -> dict:
    doc = yaml.safe_load((WORKFLOWS / "_daily_paper_reusable.yml").read_text())
    return next(iter(doc["jobs"].values()))


@pytest.mark.parametrize("workflow,line", LINES.items())
def test_scheduled_code_ref_and_manifest(workflow, line):
    doc = yaml.safe_load((WORKFLOWS / f"{workflow}.yml").read_text())
    job = next(iter(doc["jobs"].values()))
    if "uses" in job:
        assert job["uses"] == "./.github/workflows/_daily_paper_reusable.yml"
        params = job["with"]
        assert re.fullmatch(f"paper-{line}-r[1-9][0-9]*", params["runtime_tag"])
        assert re.fullmatch("[a-f0-9]{40}", params["runtime_sha"])
        assert params["ledger_tag"].startswith("paper-state-")
        reusable = _reusable_job()
        checkout, verify, *remaining = reusable["steps"]
    else:
        env = job["env"]
        assert re.fullmatch(f"paper-{line}-r[1-9][0-9]*", env["RUNTIME_TAG"])
        assert re.fullmatch("[a-f0-9]{40}", env["RUNTIME_SHA"])
        checkout, verify, *remaining = job["steps"]
        if line != "c2":
            assert env["LEDGER_TAG"].startswith("paper-state-")

    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["ref"] == "refs/tags/${{ env.RUNTIME_TAG }}"
    assert "git rev-parse HEAD" in verify["run"] and '"$RUNTIME_SHA"' in verify["run"]
    assert "exit 1" in verify["run"]
    for step in remaining:
        if step.get("uses", "").startswith("actions/checkout@"):
            assert "github.event_name == 'workflow_dispatch'" in step["if"]
            assert "env.BOOK != env.DEFAULT_BOOK" in step["if"]
    if line != "c2":
        run = next(step["run"] for step in remaining if step.get("id") in {"run_paper", "paper"})
        assert 'GITHUB_SHA="$(git rev-parse HEAD)" python scripts/run_daily_paper_ci.py' in run
    if line in {"v0138", "v0139"}:
        inputs = doc[True]["workflow_dispatch"]["inputs"]
        assert not inputs["code_ref"]["default"]
        assert inputs["verify_only"]["default"] is False


def test_runtime_mismatch_stops_before_ledger(tmp_path):
    doc = yaml.safe_load((WORKFLOWS / "daily_paper.yml").read_text())
    script = doc["jobs"]["daily-paper"]["steps"][1]["run"]
    summary = tmp_path / "summary"
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    for match in (False, True):
        result = subprocess.run(
            ["bash", "-e", "-c", script], cwd=ROOT,
            env=dict(os.environ, GITHUB_STEP_SUMMARY=str(summary), RUNTIME_TAG="paper-v0138-r1",
                     RUNTIME_SHA=head if match else "0" * 40),
        )
        assert (result.returncode == 0) == match
        assert summary.exists() == match


def test_spear_history_warmup_cannot_publish_the_account():
    doc = yaml.safe_load((WORKFLOWS / "daily_paper_spear_v0200.yml").read_text())
    assert doc[True]["workflow_dispatch"]["inputs"]["warm_only"]["default"] is False
    job = next(iter(doc["jobs"].values()))
    assert job["with"]["warm_repurchase"] is True
    assert job["with"]["warm_only"] == "${{ inputs.warm_only == true }}"
    steps = _reusable_job()["steps"]
    by_id = {step["id"]: step for step in steps if "id" in step}
    assert "inputs.warm_only == true" in by_id["history"]["if"]
    assert "inputs.warm_only != true" in by_id["paper"]["if"]
    backup = next(step for step in steps if "paper_ledger.sh backup" in step.get("run", ""))
    assert "steps.paper.outcome == 'success'" in backup["if"]
