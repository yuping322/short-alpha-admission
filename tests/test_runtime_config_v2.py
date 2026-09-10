from __future__ import annotations

import json
from pathlib import Path

import pytest

from short_alpha_admission.commands.daily import main as daily_main
from short_alpha_admission.config import (
    apply_overrides, config_sha256, default_app_config,
)
from short_alpha_admission.plugins.configs import run_config


def test_python_preset_hash_is_canonical_and_stable() -> None:
    project_root = Path.cwd()
    first = run_config("forward_paper_daily_v9", project_root=project_root)
    second = run_config("forward_paper_daily_v9", project_root=project_root)
    assert config_sha256(first) == config_sha256(second)
    assert len(config_sha256(first)) == 64


def test_runtime_defaults_match_frozen_execution_contract() -> None:
    project_root = Path.cwd()
    config = run_config("forward_paper_daily_v9", project_root=project_root)
    primary = config.primary
    assert config.capital_base_cny == 10_000_000
    assert primary.one_way_cost == pytest.approx(0.0015)
    assert primary.participation_rate == pytest.approx(0.02)
    assert primary.min_amount_cny == 20_000_000
    assert primary.max_open_gap == pytest.approx(0.07)


def test_set_override_is_strict_and_typed(tmp_path: Path) -> None:
    config = default_app_config(tmp_path)
    changed, sources = apply_overrides(config, [
        "retry.max_attempts=4", "paper.paper_slippage_bps=7.5",
        "daily.generate_review=false",
    ])
    assert changed.retry.max_attempts == 4
    assert changed.paper.paper_slippage_bps == 7.5
    assert changed.daily.generate_review is False
    assert set(sources) == {
        "retry.max_attempts", "paper.paper_slippage_bps", "daily.generate_review",
    }
    with pytest.raises(ValueError, match="unknown config field"):
        apply_overrides(config, ["paper.unknown=1"])
    with pytest.raises(ValueError, match="integer"):
        apply_overrides(config, ["retry.max_attempts=1.5"])
    with pytest.raises(ValueError, match="environment variables"):
        apply_overrides(config, [f"paths.data_root={tmp_path / 'elsewhere'}"])
    with pytest.raises(ValueError, match="unsupported daily.action"):
        apply_overrides(config, ["daily.action=legacy"])


def test_daily_plan_is_read_only(tmp_path: Path, monkeypatch, capsys) -> None:
    data_root = tmp_path / "data"
    data_root.mkdir()
    monkeypatch.setenv("SAA_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("SAA_DATA_ROOT", str(data_root))
    monkeypatch.setenv("SAA_STATE_ROOT", str(tmp_path / "state"))
    assert daily_main(["--date", "2026-09-08", "--plan"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["write_business_data"] is False
    assert [item["config_id"] for item in payload["runtime_configs"]] == [
        "unified_portfolio_v1",
    ]
    assert not (tmp_path / "state").exists()
