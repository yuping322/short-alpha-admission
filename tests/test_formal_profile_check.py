from __future__ import annotations

from pathlib import Path

import yaml

from ops.formal_profile_check import validate_formal_profile
from short_alpha_admission.plugins.resources import extension_resource


PROJECT = Path(__file__).resolve().parents[1]
PROFILE = extension_resource("profiles", "forward_paper_daily_v9.yaml")
DECISION = extension_resource("config", "formal_promotion_decisions_v1.yaml")


def test_v9_formal_profile_matches_reviewed_paper_only_decisions() -> None:
    result = validate_formal_profile(PROJECT, PROFILE, DECISION)
    assert result["status"] == "PASS"
    assert result["active_allocation"] == 0.10
    assert result["broker_live_eligible"] is False


def test_unreviewed_active_weight_is_blocked(tmp_path: Path) -> None:
    profile = yaml.safe_load(PROFILE.read_text(encoding="utf-8"))
    profile["strategies"][1]["run_state"] = "ACTIVE"
    profile["strategies"][1]["allocation"] = 0.10
    changed = tmp_path / PROFILE.name
    changed.write_text(yaml.safe_dump(profile, sort_keys=False), encoding="utf-8")

    result = validate_formal_profile(PROJECT, changed, DECISION)

    assert result["status"] == "BLOCK"
    assert any("industry_heat run_state" in error for error in result["errors"])
