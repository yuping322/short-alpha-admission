from __future__ import annotations

import json

import pytest

from short_alpha_admission.reporting.source import ReviewSourceError, RunSource


def _source(tmp_path, manifest: dict) -> RunSource:
    root = tmp_path / "run"
    root.mkdir()
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return RunSource.open(root, verify_hashes=False)


def test_strategy_path_requires_canonical_strategies_namespace(tmp_path) -> None:
    source = _source(tmp_path, {"run_id": "run", "primary_scenario": "next_open"})
    (source.path / "alpha").mkdir()

    with pytest.raises(ReviewSourceError, match="strategy directory is missing"):
        source.strategy_path("alpha")


def test_strategy_artifact_requires_declared_primary_scenario(tmp_path) -> None:
    source = _source(tmp_path, {"run_id": "run"})
    (source.path / "strategies" / "alpha" / "scenarios" / "next_open").mkdir(parents=True)

    with pytest.raises(ReviewSourceError, match="primary_scenario is missing"):
        source.strategy_artifact_path("alpha", "signal_board.parquet")
