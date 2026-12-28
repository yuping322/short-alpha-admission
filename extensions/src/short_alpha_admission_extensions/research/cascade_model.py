"""Cascade regime-transition model loader (research channel, Phase A).

Loads a **frozen coefficient snapshot** for the CSI300-style regime-
transition predictor and scores it against ``cascade_features.py``
output. Per docs/archive/onboarding/DEVELOPMENT_PLAN_BATCH2_20260720.md Phase 4, this project
does not train the model -- it only loads and scores a coefficient
artifact produced elsewhere (analysis_v2), so that no admission or
regime-check run can silently retrain-and-use in the same step.

=== Why there is no real coefficient artifact in this repository yet ===

The actual trained logistic-regression weights live in analysis_v2's
research environment and were not available to hand off into this
repository as part of this onboarding batch. Shipping fabricated
numbers under the Cascade name would misrepresent a real research
result. Instead, this module ships
``resources/config/regime/cascade_lr_v1.json`` as an explicit **placeholder**
(``status: "PLACEHOLDER_NOT_FOR_ADMISSION_USE"``, all-zero
coefficients, which score a constant 0.5 for every input). Loading it
works end-to-end so the pipeline can be exercised and tested, but
``load_cascade_model(..., require_frozen=True)`` -- the only executable strategy
call path -- refuses to run it. Whoever has access
to the real analysis_v2 training run must replace the artifact with
one whose ``status`` is ``"FROZEN"`` before Phase A can produce a real
research signal.

=== Fail-closed contract ===

- ``feature_order`` in the artifact must exactly match
  ``cascade_features.FEATURE_COLUMNS`` -- any drift raises.
- Artifact content is hash-checked against ``artifact_sha256`` if
  present in the artifact itself (self-consistency check on the
  coefficient block only, not the whole file, so metadata edits like
  updating ``notes`` do not require re-hashing).
- ``require_frozen=True`` raises unless ``status == "FROZEN"``.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission_extensions.research.cascade_features import FEATURE_COLUMNS


class CascadeModelError(RuntimeError):
    """Raised when a Cascade artifact fails a fail-closed validation check."""


@dataclass(frozen=True)
class CascadeModel:
    status: str
    feature_order: tuple[str, ...]
    td_intercept: float
    td_coef: tuple[float, ...]
    tu_intercept: float
    tu_coef: tuple[float, ...]
    source_commit: str | None
    training_window: tuple[str, str] | None

    def score(self, features: pd.DataFrame) -> pd.DataFrame:
        """Return trade_date, p_td, p_tu for rows with complete features.

        Rows with any NaN in the 12 feature columns are dropped (a
        partial feature vector cannot be scored) rather than silently
        imputed.
        """
        missing_cols = [c for c in self.feature_order if c not in features.columns]
        if missing_cols:
            raise CascadeModelError(f"features missing required columns: {missing_cols}")
        usable = features.dropna(subset=list(self.feature_order)).copy()
        if usable.empty:
            return pd.DataFrame(columns=["trade_date", "p_td", "p_tu"])
        x = usable[list(self.feature_order)].to_numpy(dtype=float)
        usable["p_td"] = _sigmoid(self.td_intercept + x @ np.array(self.td_coef))
        usable["p_tu"] = _sigmoid(self.tu_intercept + x @ np.array(self.tu_coef))
        return usable[["trade_date", "p_td", "p_tu"]].reset_index(drop=True)


def _sigmoid(z: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-z))


def _coef_block_sha256(artifact: dict[str, object]) -> str:
    block = {
        "feature_order": artifact.get("feature_order"),
        "targets": artifact.get("targets"),
    }
    payload = json.dumps(block, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(payload).hexdigest()


def load_cascade_model(path: Path, *, require_frozen: bool = False) -> CascadeModel:
    if not path.exists():
        raise CascadeModelError(f"cascade model artifact not found: {path}")
    artifact = json.loads(path.read_text(encoding="utf-8"))

    declared_hash = artifact.get("coef_block_sha256")
    if declared_hash:
        actual_hash = _coef_block_sha256(artifact)
        if actual_hash != declared_hash:
            raise CascadeModelError(
                f"cascade model artifact hash mismatch: declared={declared_hash} actual={actual_hash}"
            )

    feature_order = tuple(artifact.get("feature_order") or ())
    if feature_order != tuple(FEATURE_COLUMNS):
        raise CascadeModelError(
            f"cascade model artifact feature_order does not match cascade_features.FEATURE_COLUMNS: "
            f"artifact={feature_order} expected={tuple(FEATURE_COLUMNS)}"
        )

    status = str(artifact.get("status", "UNKNOWN"))
    if require_frozen and status != "FROZEN":
        raise CascadeModelError(
            f"cascade model artifact status is {status!r}, not FROZEN -- "
            "refusing to use a placeholder or unvalidated artifact for a real run"
        )

    targets = artifact.get("targets") or {}
    td = targets.get("TD") or {}
    tu = targets.get("TU") or {}
    training_window = artifact.get("training_window")
    return CascadeModel(
        status=status,
        feature_order=feature_order,
        td_intercept=float(td.get("intercept", 0.0)),
        td_coef=tuple(float(v) for v in td.get("coef", [0.0] * len(feature_order))),
        tu_intercept=float(tu.get("intercept", 0.0)),
        tu_coef=tuple(float(v) for v in tu.get("coef", [0.0] * len(feature_order))),
        source_commit=artifact.get("source_commit"),
        training_window=tuple(training_window) if training_window else None,
    )
