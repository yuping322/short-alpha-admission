from __future__ import annotations

"""Tests for manifest validation (Item 6d — Schema Contract Freeze)."""

import sys
from pathlib import Path

# Ensure src is on sys.path
_HERE = Path(__file__).resolve().parent.parent
_SRC = _HERE / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from short_alpha_admission.runner_integration import validate_manifest


COMPLETE_MANIFEST = {
    "git": {"sha": "abc123def456", "dirty": False},
    "resolved_config": {"config_sha256": "deadbeef"},
    "market_data": {"snapshot_sha256": "cafebabe"},
    "strategies": [
        {"card_sha256": "111111", "engineering_status": "COMPLETE"},
        {"card_sha256": "222222", "engineering_status": "DATA_BLOCKED"},
    ],
    "input_fingerprints": {"stock_daily": "aaaa", "stk_limit": "bbbb"},
    "artifacts": {
        "review_single_strategy_board.csv": "hash1",
        "review_overlap_risk_board.csv": "hash2",
    },
}


class TestValidateManifest:
    """validate_manifest() completeness checks for admission-grade output."""

    def test_complete_manifest_returns_empty(self):
        missing = validate_manifest(COMPLETE_MANIFEST)
        assert missing == [], f"Expected empty missing list, got {missing}"

    def test_empty_manifest_returns_all_required(self):
        missing = validate_manifest({})
        assert len(missing) >= 7, f"Expected >=7 missing paths, got {len(missing)}: {missing}"
        assert "git.sha" in missing

    def test_partial_manifest_missing_git(self):
        manifest = dict(COMPLETE_MANIFEST)
        manifest.pop("git", None)
        missing = validate_manifest(manifest)
        assert "git.sha" in missing
        assert "git.dirty" in missing

    def test_missing_resolved_config(self):
        manifest = dict(COMPLETE_MANIFEST)
        manifest.pop("resolved_config", None)
        missing = validate_manifest(manifest)
        assert "resolved_config.config_sha256" in missing

    def test_missing_market_data_snapshot(self):
        manifest = dict(COMPLETE_MANIFEST)
        manifest.pop("market_data", None)
        missing = validate_manifest(manifest)
        assert "market_data.snapshot_sha256" in missing

    def test_missing_strategies(self):
        manifest = dict(COMPLETE_MANIFEST)
        manifest.pop("strategies", None)
        missing = validate_manifest(manifest)
        assert "strategies[*].card_sha256" in missing

    def test_empty_strategies_list(self):
        manifest = dict(COMPLETE_MANIFEST)
        manifest["strategies"] = []
        missing = validate_manifest(manifest)
        assert "strategies[*].card_sha256" in missing

    def test_missing_strategy_card_sha256(self):
        manifest = dict(COMPLETE_MANIFEST)
        manifest["strategies"] = [{"engineering_status": "COMPLETE"}]
        missing = validate_manifest(manifest)
        assert "strategies[*].card_sha256" in missing

    def test_missing_input_fingerprints(self):
        manifest = dict(COMPLETE_MANIFEST)
        manifest.pop("input_fingerprints", None)
        missing = validate_manifest(manifest)
        assert "input_fingerprints" in missing

    def test_missing_artifacts(self):
        manifest = dict(COMPLETE_MANIFEST)
        manifest.pop("artifacts", None)
        missing = validate_manifest(manifest)
        assert "artifacts" in missing

    def test_empty_artifacts(self):
        manifest = dict(COMPLETE_MANIFEST)
        manifest["artifacts"] = {}
        missing = validate_manifest(manifest)
        assert "artifacts" in missing

    def test_strategies_with_partial_entry(self):
        manifest = dict(COMPLETE_MANIFEST)
        manifest["strategies"] = [
            {"card_sha256": "abc", "engineering_status": ""},
        ]
        missing = validate_manifest(manifest)
        assert "strategies[*].engineering_status" in missing

    def test_non_dict_manifest(self):
        missing = validate_manifest(None)
        assert len(missing) >= 7

    def test_manifest_with_extra_keys(self):
        manifest = dict(COMPLETE_MANIFEST)
        manifest["extra_field"] = "should be ignored"
        missing = validate_manifest(manifest)
        assert missing == []

    def test_manifest_strategy_engineering_status_nonempty(self):
        manifest = dict(COMPLETE_MANIFEST)
        manifest["strategies"] = [{"card_sha256": "abc", "engineering_status": "COMPLETE"}]
        missing = validate_manifest(manifest)
        assert missing == []
