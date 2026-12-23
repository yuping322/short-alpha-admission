from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from short_alpha_admission.config.runtime import PeriodSpec
from short_alpha_admission.contracts.status import derive_overall_status
from short_alpha_admission.plugins.registry import resolve_registry
from short_alpha_admission.workflows.preflight import evaluate_preflight, execute_screening
from short_alpha_admission.contracts.signals import normalise_signals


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
