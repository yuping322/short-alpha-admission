from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from short_alpha_admission.config.runtime import PeriodSpec
from short_alpha_admission.contracts.status import derive_overall_status
from short_alpha_admission.data.catalog import SourceSnapshot
from short_alpha_admission.plugins.registry import resolve_registry
from short_alpha_admission.workflows.admission import _publish_blocked_run, _run_plan, run_registered
from short_alpha_admission.workflows.preflight import evaluate_preflight, execute_screening
from short_alpha_admission.contracts.signals import normalise_signals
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


@pytest.mark.parametrize("run_id", ["../escaped", "/tmp/escaped", "nested/run", "nested\\run"])
def test_prepare_run_rejects_path_traversal(tmp_path: Path, run_id: str) -> None:
    with pytest.raises(ValueError, match="single relative path component"):
        prepare_run(tmp_path, run_id)


def test_setup_failure_is_published_as_preflight_block(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    result = run_registered(
        root=root,
        project_root=root,
        strategy_ids=["e5c"],
        start="2025-01-01",
        end="2025-01-02",
        output_root=tmp_path,
        run_id="setup-blocked",
        config_path=tmp_path / "missing.yaml",
    )
    manifest = json.loads((result / "manifest.json").read_text(encoding="utf-8"))
    report = json.loads((result / "preflight_report.json").read_text(encoding="utf-8"))
    assert manifest["preflight_status"] == "BLOCKED"
    assert manifest["run_status"] is None
    assert report["blocking_reasons"][0]["code"] == "RESOURCE_MISSING"


def test_ready_preflight_freezes_plugin_and_input_identity() -> None:
    root = Path(__file__).resolve().parents[1]
    config = _config("e5c")
    config.primary_scenario = "next_vwap"
    spec = SimpleNamespace(
        strategy_id="e5c",
        version="1",
        plugin_distribution="extensions",
        plugin_version="0.1.0",
        plugin_api_version="1",
        plugin_source_hash="source-hash",
        plugin_entry_point="extensions.registry:plugin",
    )
    provider = SimpleNamespace(
        provider_id="provider",
        api_version="1.0",
        plugin_metadata={
            "distribution": "data-extension",
            "version": "1",
            "api_version": "1",
            "entry_point": "extensions.data:plugin",
            "source_hash": "data-hash",
        },
    )
    plan = _run_plan(
        config=config,
        config_sha256="config-hash",
        specs=[spec],
        cards=[SimpleNamespace(sha256="card-hash")],
        snapshots=[SourceSnapshot(
            "stock_daily", ("one.parquet",), 1, 1, "2025-01-01", "2025-01-02",
            "data-hash", "PASS", (), "T_CLOSE", "CNY",
        )],
        provider=provider,
        scenario_list=[SimpleNamespace(scenario_id="next_vwap")],
        project_root=root,
        screening={"status": "PASS"},
    )
    assert plan["resolved_config"]["sha256"] == "config-hash"
    assert plan["strategy_roster"][0]["plugin_entry_point"] == "extensions.registry:plugin"
    assert plan["data_source_plugin"]["source_hash"] == "data-hash"


def test_screening_executes_builder_and_calculates_thresholds(tmp_path: Path) -> None:
    calls: list[tuple[str, str]] = []

    def builder(_root, start, end, *, data_provider):
        calls.append((start, end))
        signals = normalise_signals(
            pd.DataFrame({
                "signal_date": ["2025-01-01"],
                "stock_code": ["sz.000001"],
            }),
            "alpha", "1", 1, "screen", "test", "test",
        )
        return signals, pd.DataFrame()

    class Provider:
        def read(self, _dataset_id, _request):
            return pd.DataFrame({
                "trade_date": pd.to_datetime(["2025-01-01", "2025-01-02"]),
                "stock_code": ["sz.000001", "sz.000001"],
                "close": [10.0, 11.0],
            })

    result = execute_screening(
        root=tmp_path,
        specs=[SimpleNamespace(
            strategy_id="alpha", hold_days=1, uses_market_data_provider=True, builder=builder,
        )],
        provider=Provider(),
        settings={
            "enabled": True,
            "start": "2025-01-01",
            "end": "2025-01-02",
            "status": "FAIL",
            "thresholds": {"min_signal_count": 1, "min_mean_forward_return": 0.05},
        },
    )
    assert calls == [("2025-01-01", "2025-01-02")]
    assert result["status"] == "PASS"
    assert result["aggregate"]["mean_forward_return"] == pytest.approx(0.1)


def test_screening_does_not_trust_configured_pass_status(tmp_path: Path) -> None:
    result = execute_screening(
        root=tmp_path,
        specs=[],
        provider=SimpleNamespace(),
        settings={"enabled": True, "status": "PASS"},
    )
    assert result["status"] == "FAIL"
    assert result["reason"] == "screening_requires_fixed_start_and_end"
