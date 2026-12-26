"""Tests for qdata-aware raw refresh health check in short_alpha_admission.data.health."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from short_alpha_admission.data.health import _raw_refresh_health


def test_raw_refresh_health_accepts_qdata_manifest_when_served_from_qdata(tmp_path: Path) -> None:
    qroot = tmp_path / "qdata"
    qroot.mkdir()
    (qroot / "manifest.json").write_text(
        json.dumps({"generated_at": "2026-12-25T16:00:00+08:00", "tables": {}}),
        encoding="utf-8",
    )
    provider = SimpleNamespace(
        provider_id="qdata",
        data_root=tmp_path / "legacy_data",
        qdata_root=qroot,
        _qdata_datasets={"fina_indicator"},
    )
    res = _raw_refresh_health(provider, "fina_indicator", "2026-12-25")
    assert res is not None
    assert res[0] == "PASS"
    assert "qdata_observed_at" in res[1]


def test_raw_refresh_health_blocks_stale_qdata_manifest(tmp_path: Path) -> None:
    qroot = tmp_path / "qdata"
    qroot.mkdir()
    (qroot / "manifest.json").write_text(
        json.dumps({"generated_at": "2026-12-20T16:00:00+08:00"}),
        encoding="utf-8",
    )
    provider = SimpleNamespace(
        provider_id="qdata",
        data_root=tmp_path / "legacy_data",
        qdata_root=qroot,
        _qdata_datasets={"fina_indicator"},
    )
    res = _raw_refresh_health(provider, "fina_indicator", "2026-12-25")
    assert res == ("BLOCK", "fina_indicator_qdata_manifest_stale")
