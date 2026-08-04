from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from short_alpha_admission.config.runtime import PeriodSpec
from short_alpha_admission.contracts.status import derive_overall_status
from short_alpha_admission.data.catalog import SourceSnapshot
from short_alpha_admission.plugins.registry import resolve_registry
from short_alpha_admission.workflows.admission import _publish_blocked_run
from short_alpha_admission.workflows.preflight import evaluate_preflight
from short_alpha_admission.artifacts.store import prepare_run


def _config(strategy_id: str = "alpha") -> SimpleNamespace:
    return SimpleNamespace(
        run_id="preflight-test",
        mode="admission",
        start="2025-01-01",
        end="2025-01-02",
        periods=PeriodSpec(),
        benchmark_id="csi1000",
        schema_version="test/1",
        primary_scenario="next_vwap",
        allocations=(SimpleNamespace(strategy_id=strategy_id),),
    )


def test_preflight_blocks_before_run_for_blocked_source(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    spec = resolve_registry(root, ["e5c"])[0]
    card = SimpleNamespace(path=spec.card_path)
    report = evaluate_preflight(
        request_id="run-1",
        strategy_ids=["e5c"],
        specs=[spec],
        cards=[card],
        config=_config("e5c"),
        snapshots=[SimpleNamespace(logical_name="stock_daily", status="BLOCK")],
        checked_at="2026-01-01T00:00:00Z",
    )

    assert report.ready is False
    assert report.preflight_status == "BLOCKED"
    assert report.to_dict()["blocking_reasons"][0]["code"] == "DATA_BLOCKED"
    assert derive_overall_status("BLOCKED", None, None) == "BLOCKED"


def test_blocked_run_publishes_no_run_or_review_artifacts(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    spec = resolve_registry(root, ["e5c"])[0]
    report = evaluate_preflight(
        request_id="run-2",
        strategy_ids=["e5c"],
        specs=[spec],
        cards=[SimpleNamespace(path=spec.card_path)],
        config=_config("e5c"),
        snapshots=[SimpleNamespace(logical_name="stock_daily", status="BLOCK")],
        checked_at="2026-01-01T00:00:00Z",
    )

    class Provider:
        provider_id = "test-provider"
        api_version = "1"

        def snapshot(self):
            return {"snapshot_sha256": "test", "reads": []}

    staging, final = prepare_run(tmp_path, "run-2")
    result = _publish_blocked_run(
        root=root,
        project_root=root,
        config=_config("e5c"),
        config_sha256="config",
        specs=[spec],
        provider=Provider(),
        report=report,
        snapshots=[SourceSnapshot(
            "stock_daily", (), 0, 0, None, None, "fingerprint", "BLOCK", ("stale",), None, None,
        )],
        staging=staging,
        final=final,
    )
    manifest = json.loads((result / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["overall_status"] == "BLOCKED"
    assert manifest["run_status"] is None
    assert manifest["review_decision"] is None
    assert not (result / "signal_board.parquet").exists()
