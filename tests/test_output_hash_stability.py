"""Tests for output hash stability (Item 6c — Schema Contract Freeze).

Verifies that artifact hash computation is deterministic and that
the same input always produces the same SHA256 output.
"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path

import pytest

# Ensure src is on sys.path
_HERE = Path(__file__).resolve().parent.parent
_SRC = _HERE / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from short_alpha_admission.artifacts import artifact_hashes, sha256_file, git_state


# ── Known test content (manifest.json excluded from artifact_hashes by design) ──
TEST_FILES = {
    "review_single_strategy_board.csv": "strategy_id,ann_return,sharpe\ne5c,0.15,1.2\nindustry_heat,0.12,0.9\n",
    "review_overlap_risk_board.csv": "left_id,right_id,pnl_corr\ne5c,industry_heat,0.35\n",
    "review_combo_marginal_board.csv": "comparison,delta_sharpe\nleave_one_out,-0.05\n",
}

# Pre-compute expected hashes for TEST_FILES
_EXPECTED_HASHES: dict[str, str] = {
    "review_single_strategy_board.csv": "7fb155087d06c19e4e04e0b980e675b49413b5460ffa822b0a88f2f6e1033c7e",
    "review_overlap_risk_board.csv": "aaf6b669053b679d103894d1c74a86d091e65e4ffbeaa6d102573f0823a154d1",
    "review_combo_marginal_board.csv": "d2788c32ea857648ca22886b7dad5bd16b3378d3f24f478bdc7665860d7930e6",
}


# ── Fixtures ─────────────────────────────────────────────────────────────

@pytest.fixture
def temp_run_dir() -> Path:
    """Create a temporary run directory with known file content."""
    tmp = Path(tempfile.mkdtemp(suffix="_hash_test"))
    for name, content in TEST_FILES.items():
        (tmp / name).write_text(content, encoding="utf-8")
    yield tmp
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)


@pytest.fixture
def expected_manifest() -> Path:
    """Create and return a frozen expected_manifest.json for hash comparison.

    Note: manifest.json is intentionally excluded from artifact_hashes
    to avoid circular hashing (manifest contains artifact hashes).
    """
    tmp = Path(tempfile.mkdtemp(suffix="_expected"))
    manifest = {
        "schema": "expected_artifact_hashes/1.0",
        "artifacts": dict(_EXPECTED_HASHES),
    }
    (tmp / "expected_manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    yield tmp / "expected_manifest.json"
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)


# ── Tests: sha256_file ───────────────────────────────────────────────────

class TestSha256File:
    """sha256_file() — single-file SHA256 computation."""

    def test_sha256_known_content(self, temp_run_dir):
        path = temp_run_dir / "review_single_strategy_board.csv"
        expected = _EXPECTED_HASHES["review_single_strategy_board.csv"]
        actual = sha256_file(path)
        assert actual == expected, f"Expected {expected}, got {actual}"

    def test_sha256_deterministic(self, temp_run_dir):
        path = temp_run_dir / "review_single_strategy_board.csv"
        h1 = sha256_file(path)
        h2 = sha256_file(path)
        assert h1 == h2, "Hash should be deterministic"

    def test_sha256_empty_file(self, tmp_path):
        empty = tmp_path / "empty.csv"
        empty.write_text("", encoding="utf-8")
        expected = hashlib.sha256(b"").hexdigest()
        assert sha256_file(empty) == expected

    def test_sha256_missing_file(self, tmp_path):
        missing = tmp_path / "does_not_exist.csv"
        with pytest.raises(FileNotFoundError):
            sha256_file(missing)


# ── Tests: artifact_hashes ───────────────────────────────────────────────

class TestArtifactHashes:
    """artifact_hashes() — multi-file hash dict."""

    def test_all_files_hashed(self, temp_run_dir):
        hashes = artifact_hashes(temp_run_dir)
        for name in TEST_FILES:
            assert name in hashes, f"Missing hash for {name}"

    def test_hash_values_match(self, temp_run_dir):
        hashes = artifact_hashes(temp_run_dir)
        for name, expected in _EXPECTED_HASHES.items():
            assert hashes.get(name) == expected, f"Mismatch for {name}"

    def test_deterministic(self, temp_run_dir):
        h1 = artifact_hashes(temp_run_dir)
        h2 = artifact_hashes(temp_run_dir)
        assert h1 == h2

    def test_empty_directory(self, tmp_path):
        hashes = artifact_hashes(tmp_path)
        assert hashes == {}

    def test_subdirectories_included(self, temp_run_dir):
        nested = temp_run_dir / "subdir"
        nested.mkdir()
        (nested / "nested.csv").write_text("a,b\n1,2\n")
        hashes = artifact_hashes(temp_run_dir)
        assert "subdir/nested.csv" in hashes

    def test_manifest_json_excluded(self, temp_run_dir):
        """manifest.json is intentionally excluded from artifact_hashes."""
        (temp_run_dir / "manifest.json").write_text('{"run_id":"test"}')
        hashes = artifact_hashes(temp_run_dir)
        assert "manifest.json" not in hashes

    def test_pycache_excluded(self, temp_run_dir):
        pycache = temp_run_dir / "__pycache__"
        pycache.mkdir()
        (pycache / "ignored.pyc").write_text("fake")
        hashes = artifact_hashes(temp_run_dir)
        for name in hashes:
            assert "__pycache__" not in name


# ── Tests: Hash stability against frozen manifest ─────────────────────────

class TestHashStabilityAgainstExpected:
    """Compare computed hashes against frozen expected_manifest."""

    def test_hashes_match_frozen(self, temp_run_dir, expected_manifest):
        actual = artifact_hashes(temp_run_dir)
        expected = json.loads(expected_manifest.read_text())["artifacts"]
        diffs = {k for k in expected if actual.get(k) != expected[k]}
        assert not diffs, f"Hash differences: {diffs}"

    def test_frozen_manifest_no_missing_artifacts(self, temp_run_dir, expected_manifest):
        actual = artifact_hashes(temp_run_dir)
        expected = json.loads(expected_manifest.read_text())["artifacts"]
        missing = [k for k in expected if k not in actual]
        assert not missing, f"Missing from output: {missing}"

    def test_frozen_manifest_no_extra_artifacts(self, temp_run_dir, expected_manifest):
        actual = artifact_hashes(temp_run_dir)
        expected = json.loads(expected_manifest.read_text())["artifacts"]
        extra = [k for k in actual if k not in expected]
        assert not extra, f"Extra artifacts: {extra}"


# ── Tests: git_state ─────────────────────────────────────────────────────

class TestGitState:
    """git_state() — repo Git metadata snapshot."""

    def test_git_state_has_sha(self):
        state = git_state(Path.cwd())
        assert "git_sha" in state
        assert len(state["git_sha"]) == 40

    def test_git_state_has_dirty(self):
        state = git_state(Path.cwd())
        assert "git_dirty" in state
        assert isinstance(state["git_dirty"], bool)

    def test_git_state_root_path(self):
        state = git_state(Path.cwd())
        assert state  # should not be empty

