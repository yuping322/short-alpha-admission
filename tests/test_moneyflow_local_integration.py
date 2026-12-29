from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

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


def _check_registered_builder(spec, provider) -> None:
    if not spec.uses_market_data_provider:
        # A frozen model consumes its verified score publication, not a live feed.
        assert spec.metadata.get("source_quality") == "local_artifact", "undeclared data source"
    # A strategy resolves frozen publications from the project (or SAA_STATE_ROOT).
    # Only the provider receives the independent SAA_TEST_DATA_ROOT.
    if spec.strategy_id == "cascade_regime_v1":
        # This registry entry is archived until frozen coefficients are supplied.
        with pytest.raises(CascadeModelError, match="not FROZEN"):
            spec.builder(PROJECT_ROOT, "2025-01-01", "2025-03-31", data_provider=provider)
        return
    # Sparse event overlays need a complete event cycle, including index changes.
    annual = {"lhb_s_grade_neglect_hi", "idx_rebal_semiannual_v1"}
    end = "2025-12-31" if spec.strategy_id in annual else "2025-03-31"
    kwargs = {"data_provider": provider} if spec.uses_market_data_provider else {}
    signals, observations = spec.builder(PROJECT_ROOT, "2025-01-01", end, **kwargs)
    assert not signals.empty, f"empty signals through {end}"
    assert not observations.empty, f"empty observations through {end}"
    if not spec.uses_market_data_provider:
        assert signals["source_quality"].eq("local_artifact").all()
        fingerprints = observations["source_fingerprint"]
        assert fingerprints.notna().all() and fingerprints.str.fullmatch("[a-f0-9]{64}").all()
        assert fingerprints.nunique() == 1, "mixed score publications"


def test_all_registered_strategies_build_from_project_provider() -> None:
    provider = LocalTushareProvider(_data_root())
    _check_registry(resolve_registry(PROJECT_ROOT), provider)


def _check_registry(specs, provider) -> None:
    # Keep a single skip without local data. With data, report all blocked
    # strategies instead of leaving the rest of the registry untested.
    failures = []
    specs = list(specs)
    assert specs
    for spec in specs:
        try:
            _check_registered_builder(spec, provider)
        except (Exception, pytest.fail.Exception) as exc:
            failures.append(f"{spec.strategy_id}: {type(exc).__name__}: {exc}")
    if failures:
        pytest.fail(f"{len(failures)}/{len(specs)} strategy checks failed\n" + "\n".join(failures))


def test_registry_reports_every_failure_and_keeps_project_and_data_roots_separate(tmp_path) -> None:
    provider = SimpleNamespace(data_root=tmp_path)

    def missing(root, start, end, *, data_provider):
        assert root == PROJECT_ROOT and data_provider is provider
        raise FileNotFoundError("missing daily snapshot")

    def empty(root, start, end, *, data_provider):
        return pd.DataFrame(), pd.DataFrame()

    specs = [SimpleNamespace(strategy_id=sid, builder=builder, uses_market_data_provider=True)
             for sid, builder in [("first", missing), ("second", empty)]]
    with pytest.raises(pytest.fail.Exception) as error:
        _check_registry(specs, provider)
    assert "first: FileNotFoundError: missing daily snapshot" in str(error.value)
    assert "second: AssertionError: empty signals" in str(error.value)


def test_artifact_builder_must_supply_a_single_publication_fingerprint() -> None:
    def publication(root, start, end):
        assert root == PROJECT_ROOT
        return pd.DataFrame({"source_quality": ["local_artifact"]}), scores

    scores = pd.DataFrame({"source_fingerprint": ["a" * 64, "a" * 64]})
    spec = SimpleNamespace(
        strategy_id="model", uses_market_data_provider=False,
        metadata={"source_quality": "local_artifact"}, builder=publication,
    )
    _check_registered_builder(spec, object())
    scores.loc[0, "source_fingerprint"] = "b" * 64
    with pytest.raises(AssertionError, match="mixed score publications"):
        _check_registered_builder(spec, object())
    scores.loc[0, "source_fingerprint"] = None
    with pytest.raises(AssertionError):
        _check_registered_builder(spec, object())
    spec.metadata.clear()
    with pytest.raises(AssertionError, match="undeclared data source"):
        _check_registered_builder(spec, object())
