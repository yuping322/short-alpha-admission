from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

import short_alpha_admission.data.release as data_release


def test_ready_retry_supersedes_a_blocked_release(tmp_path: Path, monkeypatch) -> None:
    profile = tmp_path / "forward.yaml"
    profile.write_text("schema_version: admission_config/1.1\n", encoding="utf-8")
    release_root = tmp_path / "releases"
    final = release_root / "trade_date=2026-07-17"
    final.mkdir(parents=True)
    (final / "manifest.json").write_text(json.dumps({
        "schema_version": "data_release/1.1", "status": "DATA_BLOCKED",
    }), encoding="utf-8")

    health = pd.DataFrame([{
        "strategy_id": "__daily_release__", "dataset_id": "stock_daily",
        "logical_name": "stock_daily", "trade_date": "2026-07-17",
        "status": "PASS", "reason": "current_trade_date_present", "row_count": 1,
    }])
    monkeypatch.setattr(data_release, "data_release_root", lambda _: release_root)
    monkeypatch.setattr(data_release, "verify_release", lambda *_: (health, {"provider_id": "fake"}))

    result = data_release.publish_existing_release(tmp_path, tmp_path, profile, "2026-07-17")

    assert result.parent == final
    assert result.name.startswith("profile=")
    manifest = json.loads((result / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "DATA_READY"
    assert manifest["schema_version"] == "data_release/1.2"
    assert (result / "read_set_manifest.json").exists()
    legacy_manifest = json.loads((final / "manifest.json").read_text(encoding="utf-8"))
    assert legacy_manifest["status"] == "DATA_BLOCKED"


def test_release_profile_hash_is_part_of_identity(tmp_path: Path, monkeypatch) -> None:
    profile = tmp_path / "forward.yaml"
    profile.write_text("schema_version: admission_config/1.1\nprofile: one\n", encoding="utf-8")
    release_root = tmp_path / "releases"
    final = release_root / "trade_date=2026-07-17"
    final.mkdir(parents=True)
    (final / "manifest.json").write_text(json.dumps({
        "schema_version": "data_release/1.1", "status": "DATA_READY",
        "profile_sha256": "old-profile",
    }), encoding="utf-8")
    health = pd.DataFrame([{"status": "PASS"}])
    monkeypatch.setattr(data_release, "data_release_root", lambda _: release_root)
    monkeypatch.setattr(data_release, "verify_release", lambda *_: (health, {"provider_id": "fake"}))

    result = data_release.publish_existing_release(tmp_path, tmp_path, profile, "2026-07-17")

    manifest = json.loads((result / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["profile_sha256"] != "old-profile"
    # The legacy date-only receipt is preserved while the new profile-scoped
    # receipt is published beside it.
    legacy_manifest = json.loads((final / "manifest.json").read_text(encoding="utf-8"))
    assert legacy_manifest["profile_sha256"] == "old-profile"


def test_same_status_retry_supersedes_stale_lhb_evidence(tmp_path: Path, monkeypatch) -> None:
    profile = tmp_path / "forward.yaml"
    profile.write_text("schema_version: admission_config/1.1\n", encoding="utf-8")
    release_root = tmp_path / "releases"
    warning = pd.DataFrame([{
        "strategy_id": "lhb_overlay", "dataset_id": "lhb_detail_summary",
        "logical_name": "lhb_detail_summary", "trade_date": "2026-07-17",
        "status": "WARN", "reason": "event_source_unconfirmed_or_stale", "row_count": 0,
    }])
    recovered = warning.assign(
        status="PASS", reason="current_trade_date_present", row_count=12,
    )
    responses = iter([(warning, {"provider_id": "fake"}), (recovered, {"provider_id": "fake"})])
    monkeypatch.setattr(data_release, "data_release_root", lambda _: release_root)
    monkeypatch.setattr(data_release, "verify_release", lambda *_: next(responses))

    first = data_release.publish_existing_release(tmp_path, tmp_path, profile, "2026-07-17")
    assert pd.read_csv(first / "source_status.csv").iloc[0].status == "WARN"

    second = data_release.publish_existing_release(tmp_path, tmp_path, profile, "2026-07-17")

    assert second == first
    assert pd.read_csv(second / "source_status.csv").iloc[0].status == "PASS"
    superseded = list((release_root / ".superseded_release_artifacts").glob("trade_date=2026-07-17.*"))
    assert len(superseded) == 1
    assert pd.read_csv(superseded[0] / "source_status.csv").iloc[0].status == "WARN"


def test_same_health_retry_supersedes_when_read_set_changes(tmp_path: Path, monkeypatch) -> None:
    profile = tmp_path / "forward.yaml"
    profile.write_text("schema_version: admission_config/1.1\n", encoding="utf-8")
    release_root = tmp_path / "releases"
    health = pd.DataFrame([{"status": "PASS", "dataset_id": "stock_daily"}])
    first_snapshot = {"provider_id": "fake", "source_files": [{"path": "daily.parquet", "sha256": "one"}]}
    second_snapshot = {"provider_id": "fake", "source_files": [{"path": "daily.parquet", "sha256": "two"}]}
    responses = iter([(health, first_snapshot), (health, second_snapshot)])
    monkeypatch.setattr(data_release, "data_release_root", lambda _: release_root)
    monkeypatch.setattr(data_release, "verify_release", lambda *_: next(responses))
    first = data_release.publish_existing_release(tmp_path, tmp_path, profile, "2026-07-17")
    second = data_release.publish_existing_release(tmp_path, tmp_path, profile, "2026-07-17")
    assert second == first
    manifest = json.loads((second / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["read_set_sha256"] != json.loads(((release_root / ".superseded_release_artifacts").glob("*").__next__() / "manifest.json").read_text(encoding="utf-8"))["read_set_sha256"]
