"""Tests for the Cascade model loader (cascade_model.py).

Covers the fail-closed contract: feature-order drift, hash mismatch, and
the placeholder-artifact refusal under require_frozen=True.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission_extensions.research.cascade_features import FEATURE_COLUMNS
from short_alpha_admission_extensions.research.cascade_model import (
    CascadeModelError,
    load_cascade_model,
)


PROJECT_ROOT = Path(__file__).resolve().parent.parent
PLACEHOLDER_PATH = (
    PROJECT_ROOT / "extensions" / "src" / "short_alpha_admission_extensions"
    / "resources" / "config" / "regime" / "cascade_lr_v1.json"
)


def _write_artifact(tmp_path: Path, **overrides) -> Path:
    import hashlib

    feature_order = overrides.get("feature_order", list(FEATURE_COLUMNS))
    targets = overrides.get("targets", {
        "TD": {"intercept": 0.1, "coef": [0.05] * len(feature_order)},
        "TU": {"intercept": -0.1, "coef": [-0.05] * len(feature_order)},
    })
    block = {"feature_order": feature_order, "targets": targets}
    payload = json.dumps(block, sort_keys=True, separators=(",", ":")).encode()
    real_hash = hashlib.sha256(payload).hexdigest()

    artifact = {
        "schema_version": "cascade_lr_artifact/1.0",
        "status": overrides.get("status", "FROZEN"),
        "feature_order": feature_order,
        "targets": targets,
        "coef_block_sha256": overrides.get("coef_block_sha256", real_hash),
        "source_commit": overrides.get("source_commit"),
        "training_window": overrides.get("training_window"),
    }
    path = tmp_path / "cascade_lr_test.json"
    path.write_text(json.dumps(artifact), encoding="utf-8")
    return path


class TestPlaceholderArtifact:
    def test_placeholder_loads_without_require_frozen(self):
        model = load_cascade_model(PLACEHOLDER_PATH, require_frozen=False)
        assert model.status == "PLACEHOLDER_NOT_FOR_ADMISSION_USE"

    def test_placeholder_rejected_with_require_frozen(self):
        with pytest.raises(CascadeModelError, match="not FROZEN"):
            load_cascade_model(PLACEHOLDER_PATH, require_frozen=True)

    def test_placeholder_scores_constant_half(self):
        model = load_cascade_model(PLACEHOLDER_PATH, require_frozen=False)
        features = pd.DataFrame({
            "trade_date": pd.bdate_range("2024-01-01", periods=3),
            **{col: np.random.randn(3) for col in FEATURE_COLUMNS},
        })
        scored = model.score(features)
        assert scored["p_td"].to_numpy() == pytest.approx(0.5)
        assert scored["p_tu"].to_numpy() == pytest.approx(0.5)


class TestFailClosedValidation:
    def test_missing_file_raises(self, tmp_path):
        with pytest.raises(CascadeModelError, match="not found"):
            load_cascade_model(tmp_path / "does_not_exist.json")

    def test_feature_order_drift_raises(self, tmp_path):
        bad_order = list(FEATURE_COLUMNS)
        bad_order[0], bad_order[1] = bad_order[1], bad_order[0]
        path = _write_artifact(tmp_path, feature_order=bad_order)
        with pytest.raises(CascadeModelError, match="feature_order"):
            load_cascade_model(path)

    def test_hash_mismatch_raises(self, tmp_path):
        path = _write_artifact(tmp_path, coef_block_sha256="0" * 64)
        with pytest.raises(CascadeModelError, match="hash mismatch"):
            load_cascade_model(path)

    def test_valid_frozen_artifact_loads(self, tmp_path):
        path = _write_artifact(tmp_path, status="FROZEN")
        model = load_cascade_model(path, require_frozen=True)
        assert model.status == "FROZEN"
        assert model.feature_order == tuple(FEATURE_COLUMNS)


class TestScoring:
    def test_score_drops_incomplete_rows(self, tmp_path):
        path = _write_artifact(tmp_path)
        model = load_cascade_model(path)
        features = pd.DataFrame({
            "trade_date": pd.bdate_range("2024-01-01", periods=3),
            **{col: [1.0, np.nan, 2.0] for col in FEATURE_COLUMNS},
        })
        scored = model.score(features)
        assert len(scored) == 2

    def test_score_missing_columns_raises(self, tmp_path):
        path = _write_artifact(tmp_path)
        model = load_cascade_model(path)
        features = pd.DataFrame({"trade_date": pd.bdate_range("2024-01-01", periods=2)})
        with pytest.raises(CascadeModelError, match="missing required columns"):
            model.score(features)

    def test_nonzero_coefficients_produce_varying_scores(self, tmp_path):
        path = _write_artifact(tmp_path)
        model = load_cascade_model(path)
        features = pd.DataFrame({
            "trade_date": pd.bdate_range("2024-01-01", periods=2),
            **{col: [0.0, 5.0] for col in FEATURE_COLUMNS},
        })
        scored = model.score(features)
        assert scored["p_td"].iloc[0] != scored["p_td"].iloc[1]
