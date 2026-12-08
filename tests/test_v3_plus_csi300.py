from pathlib import Path
import json

import pandas as pd
import pytest

from short_alpha_admission.config.card_loader import load_card
from short_alpha_admission.contracts.signals import validate_signals
from short_alpha_admission.infrastructure.files import sha256_file
from short_alpha_admission.infrastructure.paths import canonical_output_root
from short_alpha_admission.plugins.configs import run_config
from short_alpha_admission.plugins.registry import resolve_registry
from short_alpha_admission_extensions.strategies.v3_plus_csi300 import (
    HORIZON, MODEL_WEIGHT, STRATEGY_ID, UPSTREAM_REVISION, VERSION, blend_score,
)

ROOT = Path(__file__).resolve().parents[1]


def test_registry_strategy_consumes_verified_research_scores(tmp_path, monkeypatch):
    monkeypatch.setenv("SAA_STATE_ROOT", str(tmp_path))
    spec = resolve_registry(ROOT, [STRATEGY_ID])[0]
    card = load_card(spec.card_path)
    assert spec.default_weight == card.max_portfolio_weight == 0
    assert spec.hold_days == card.hold_days == HORIZON
    assert spec.metadata["evaluation_mode"] == "factor_research"
    profile = run_config("v3_plus_csi300_research", project_root=ROOT)
    assert [item.strategy_id for item in profile.allocations] == [STRATEGY_ID]
    assert profile.allocations[0].participation_role == "OBSERVATION"

    base = canonical_output_root(ROOT) / "strategy_artifacts" / STRATEGY_ID
    with pytest.raises(ValueError, match="publication is required"):
        spec.builder(ROOT, "2026-12-04", "2026-12-07")
    base.mkdir(parents=True)
    frame = pd.DataFrame({
        "signal_date": pd.to_datetime(["2025-02-14", "2025-02-17", "2026-12-07"]),
        "stock_code": ["302132.SZ", "302132.SZ", "000001.SZ"],
        "industry": ["军工", "军工", "银行"], "score": [0.7, 0.7, 0.8], "score_raw": [0.01, 0.01, 0.02],
        "trained_at": pd.to_datetime(["2025-02-05", "2025-02-05", "2026-12-01"]),
        "training_label_max_date": pd.to_datetime(["2025-01-27", "2025-01-27", "2026-11-30"]),
    })
    path = base / "scores.parquet"
    frame.to_parquet(path, index=False)
    digest = sha256_file(path)
    (base / "manifest.json").write_text(json.dumps({
        "schema_version": "v3_plus_scores/1", "strategy_id": STRATEGY_ID, "strategy_version": VERSION,
        "first_signal_date": "2025-02-14", "last_signal_date": "2026-12-07",
        "horizon": HORIZON, "blend_weight": MODEL_WEIGHT, "upstream_revision": UPSTREAM_REVISION,
        "score_sha256": digest, "universe": "000300.SH", "signal_semantics": "factor_research",
    }))
    signals, observations = spec.builder(ROOT, "2026-12-07", "2026-12-07")
    validate_signals(signals)
    assert signals.stock_code.tolist() == ["sz.000001"]
    assert signals.target_weight.tolist() == [0.05]
    assert signals.source_fingerprint.tolist() == [digest]
    assert observations.stock_code.tolist() == ["sz.000001"]
    rename_signals, _ = spec.builder(ROOT, "2025-02-14", "2025-02-17")
    assert rename_signals.stock_code.tolist() == ["sz.300114", "sz.302132"]
    with pytest.raises(ValueError, match="before requested"):
        spec.builder(ROOT, "2026-12-07", "2026-12-08")
    frame.assign(score=1.0).to_parquet(path, index=False)
    with pytest.raises(ValueError, match="hash mismatch"):
        spec.builder(ROOT, "2026-12-04", "2026-12-07")
    frame.assign(training_label_max_date=frame.trained_at).to_parquet(path, index=False)
    manifest_path = base / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["score_sha256"] = sha256_file(path)
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="label availability"):
        spec.builder(ROOT, "2026-12-04", "2026-12-07")


def test_blend_ranks_within_industry_and_keeps_rank_when_model_is_missing():
    baseline = pd.Series([1.0, 3.0, 2.0, 100.0])
    prediction = pd.Series([0.3, 0.1, float("nan"), -1.0])
    groups = pd.Series(["A", "A", "A", "B"])
    score = blend_score(baseline, prediction, groups)
    assert score.tolist() == pytest.approx([2 / 3, 0.75, 2 / 3, 1.0])
