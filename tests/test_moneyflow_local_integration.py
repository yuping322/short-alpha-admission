from __future__ import annotations

import os
from pathlib import Path

import pandas as pd
import pytest

from short_alpha_admission_extensions.data_sources.local_tushare import LocalTushareProvider
from short_alpha_admission_extensions.research.cascade_model import CascadeModelError
from short_alpha_admission.plugins.registry import resolve_registry
from short_alpha_admission_extensions.strategies.moneyflow import build_moneyflow_repair


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _data_root() -> Path:
    configured = os.environ.get("SAA_TEST_DATA_ROOT")
    if not configured:
        pytest.skip("requires SAA_TEST_DATA_ROOT pointing to a complete local market-data release")
    root = Path(configured).expanduser()
    if not root.exists():
        pytest.skip("requires a local market-data release; set SAA_TEST_DATA_ROOT")
    return root


def test_moneyflow_repair_uses_local_provider_end_to_end() -> None:
    root = _data_root()
    provider = LocalTushareProvider(root)
    signals, observations = build_moneyflow_repair(
        root, "2025-01-01", "2025-03-31", data_provider=provider,
    )
    assert not signals.empty
    assert not observations.empty
    assert signals["source_quality"].eq("local_contract_v1").all()
    assert pd.to_datetime(signals["known_at"], utc=True).dt.hour.eq(12).all()
    assert {record["dataset_id"] for record in provider.snapshot()["reads"]} >= {
        "stock_daily", "daily_basic", "moneyflow", "universe_csi1000_pit",
    }


def test_all_registered_strategies_build_from_project_provider() -> None:
    root = _data_root()
    project = PROJECT_ROOT
    provider = LocalTushareProvider(root)
    for spec in resolve_registry(project):
        assert spec.uses_market_data_provider
        if spec.strategy_id == "cascade_regime_v1":
            # This registry entry is deliberately ARCHIVED until a real
            # frozen coefficient artifact is supplied; its builder must fail
            # closed instead of emitting placeholder signals.
            with pytest.raises(CascadeModelError, match="not FROZEN"):
                spec.builder(root, "2025-01-01", "2025-03-31", data_provider=provider)
            continue
        # This sparse overlay has no surviving Q1 events after the gap gate.
        # Use a full year for it while keeping the same non-empty contract.
        end = "2025-12-31" if spec.strategy_id == "lhb_s_grade_neglect_hi" else "2025-03-31"
        signals, observations = spec.builder(root, "2025-01-01", end, data_provider=provider)
        assert not signals.empty, spec.strategy_id
        assert not observations.empty, spec.strategy_id
