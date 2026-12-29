"""Offline GitHub sources for the A/B scheduled collector."""

from datetime import date
import hashlib
from io import BytesIO
import json
from pathlib import Path
import tarfile
import zipfile

import pandas as pd
import pytest

from short_alpha_admission_extensions.research.ab_review import collect as c


def _digest(blob):
    return "sha256:" + hashlib.sha256(blob).hexdigest()


@pytest.fixture
def source(monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", c.github.REPO)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setattr(c, "_as_of", lambda: date(2026, 12, 28))
    workflow, book, asset = "daily_paper_test.yml", "test_book", "test.tar.gz"
    monkeypatch.setattr(
        c.ledgers, "ledger_inventory", lambda: [(workflow, book, "paper-test", asset)]
    )
    monkeypatch.setattr(c.ledgers, "runtime_pins", lambda: [(workflow, "v1", "1" * 40)])
    folder = "sessions/trade_date=2026-12-28/"
    artifacts = {"netted_orders.parquet": b"orders", "planned_orders.parquet": b"legs"}
    manifest = json.dumps(
        dict(
            trade_date="2026-12-28",
            run_id=book,
            status="COMPLETE",
            code_revision="1" * 40,
            created_at="2026-12-28T21:00:00+08:00",
            artifacts={
                name: hashlib.sha256(data).hexdigest()
                for name, data in artifacts.items()
            },
        )
    ).encode()
    release = BytesIO()
    with tarfile.open(fileobj=release, mode="w:gz") as tar:
        info = tarfile.TarInfo(folder + "manifest.json")
        info.size = len(manifest)
        tar.addfile(info, BytesIO(manifest))
    blob = release.getvalue()
    meta = dict(
        id=6,
        name=asset,
        state="uploaded",
        label="2026-12-28",
        size=len(blob),
        digest=_digest(blob),
    )
    monkeypatch.setattr(
        c.ledgers, "github", lambda key: dict(draft=False, assets=[meta])
    )
    monkeypatch.setattr(c, "_download", lambda aid, path: path.write_bytes(blob))
    archive = BytesIO()
    with zipfile.ZipFile(archive, "w") as zipped:
        for name, data in artifacts.items():
            zipped.writestr(folder + name, data)
        zipped.writestr(folder + "manifest.json", manifest)
    item = dict(
        id=10,
        name="daily-paper-test-report-1",
        workflow_run=dict(id=13),
        expired=False,
        updated_at="2026-12-28T14:00:00Z",
        digest=_digest(archive.getvalue()),
    )
    details = dict(
        id=13,
        status="completed",
        path=f".github/workflows/{workflow}",
        head_branch="main",
        head_repository=dict(full_name=c.github.REPO),
        event="schedule",
        updated_at="2026-12-28T15:00:00Z",
    )
    calls = []

    def api(endpoint):
        calls.append(endpoint)
        if endpoint == "runs/13":
            return json.dumps(details).encode()
        if endpoint == "artifacts/10/zip":
            return archive.getvalue()
        assert endpoint == "artifacts?per_page=100&page=1"
        return json.dumps(dict(artifacts=[item])).encode()

    monkeypatch.setattr(c.github, "api", api)
    return meta, item, details, calls


def read(path: Path):
    return json.loads(path.read_text())


def test_incremental_verified_archives_and_receipt_expiry(source, tmp_path):
    meta, item, _, calls = source
    root = tmp_path / "a"
    result = c.collect(root)
    assert result["complete"] and result["receipts"] == 1 and not result["issues"]
    assert result["as_of"] == "2026-12-28"
    assert read(root / "release_sha256.json") == {"test.tar.gz": meta["digest"][7:]}
    proof = root / "proof"
    receipt = read(proof / "receipts.jsonl")
    assert receipt["scope"] == "full"
    assert receipt["visible_at"] == "2026-12-28T23:00:00+08:00"
    calls.clear()
    item["expired"] = True
    assert c.collect(tmp_path / "b", proof) == result
    assert read(tmp_path / "b/proof/receipts.jsonl") == receipt
    item["expired"] = False
    assert c.collect(tmp_path / "c", proof) == result
    assert "runs/13" not in calls and "artifacts/10/zip" not in calls
    with pytest.raises(FileExistsError):
        c.collect(root)
    with pytest.raises(ValueError, match="历史凭证"):
        c.collect(proof / "overwrite", proof)


@pytest.mark.parametrize(
    "field,value",
    [
        ("label", "2026-12-25"),
        ("label", "2026-12-29"),
        ("size", 1),
        ("digest", "sha256:" + "0" * 64),
    ],
)
def test_stale_future_or_mismatched_packs_do_not_reach_analysis(
    source, tmp_path, field, value
):
    source[0][field] = value
    out = tmp_path / "output"
    result = c.collect(out)
    assert not result["complete"] and result["issues"] and result["books"] == 0
    assert result["receipts"] == 1 and not list((out / "archives").iterdir())
    assert read(out / "release_sha256.json") == {}


@pytest.mark.parametrize(
    "wrong",
    [
        {"head_branch": "other"},
        {"head_repository": {"full_name": "fork/other"}},
        {"path": ".github/workflows/other.yml"},
        {"status": "in_progress"},
        {"event": "pull_request_target"},
    ],
)
def test_untrusted_runs_are_rejected_before_zip_download(source, tmp_path, wrong):
    _, _, details, calls = source
    details.update(wrong)
    result = c.collect(tmp_path / "out")
    assert result["complete"] and not result["receipts"] and result["issues"]
    assert "artifacts/10/zip" not in calls


def test_retry_bad_artifact_without_leaking_errors(source, tmp_path, monkeypatch):
    item = source[1]
    good = item["digest"]
    item["digest"] = _digest(b"other")
    result = c.collect(tmp_path / "first")
    assert result["receipts"] == 0
    proof = tmp_path / "first/proof"
    assert pd.read_csv(proof / "inventory.csv").status.item() == "ValueError"
    item["digest"] = good
    result = c.collect(tmp_path / "second", proof)
    assert result["receipts"] == 1

    def unavailable(_):
        raise OSError("sensitive error")

    monkeypatch.setattr(c.github, "api", unavailable)
    result = c.collect(tmp_path / "third", tmp_path / "second/proof")
    assert (
        result["receipts"] == 1 and result["issues"] and "sensitive" not in str(result)
    )


def test_foreign_repository_and_stale_pin(source, tmp_path, monkeypatch):
    monkeypatch.setattr(
        c.ledgers, "runtime_pins", lambda: [("daily_paper_test.yml", "v2", "2" * 40)]
    )
    assert not c.collect(tmp_path / "old")["complete"]
    monkeypatch.setenv("GITHUB_REPOSITORY", "fork/other")
    with pytest.raises(ValueError, match="main"):
        c.collect(tmp_path / "foreign")
    assert not (tmp_path / "foreign").exists()


def test_trading_day_via_shared_client_and_sanitized_failure(monkeypatch):
    from datetime import datetime
    from short_alpha_admission_extensions.research.ab_review import auto_market

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            assert tz.key == "Asia/Shanghai"
            return cls(2026, 12, 28, 11, 17, tzinfo=tz)

    class FakeAPI:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def query(self, name, **query):
            assert name == "trade_cal" and query["exchange"] == "SSE"
            assert query["end_date"] == "20261227"
            return pd.DataFrame(
                dict(cal_date=["20261227", "20261226", "20261225"], is_open=[0, 0, 1])
            )

    monkeypatch.setattr(c, "datetime", Clock)
    monkeypatch.setattr(auto_market, "TushareClient", FakeAPI)
    assert c._as_of() == date(2026, 12, 25)

    def fail(*args, **kwargs):
        raise RuntimeError("sensitive")

    monkeypatch.setattr(FakeAPI, "query", fail)
    with pytest.raises(ValueError, match="上一交易日") as failure:
        c._as_of()
    assert "sensitive" not in str(failure.value)


def test_incremental_cold_start_has_request_budget(source, monkeypatch, tmp_path):
    item = source[1]
    calls = source[3]
    api = c.github.api

    def pages(key):
        if key.startswith("artifacts?"):
            return json.dumps({"artifacts": [dict(item, id=19), item]})
        return api(key)

    monkeypatch.setattr(c.github, "api", pages)
    monkeypatch.setattr(c, "_MAX_NEW", 1)
    result = c.collect(tmp_path / "a")
    assert result["receipts"] == 1
    assert "待下次补采 1" in result["issues"][0]
    assert calls == ["runs/13", "artifacts/10/zip"]


def test_excluded_push_does_not_poison_verified_coverage(source, tmp_path):
    _, item, details, calls = source
    assert c.collect(tmp_path / "first")["receipts"] == 1
    item["id"] = 11
    details["event"] = "push"
    result = c.collect(tmp_path / "second", tmp_path / "first/proof")
    assert not result["issues"] and result["receipts"] == 1
    assert "artifacts/11/zip" not in calls
    assert pd.read_csv(tmp_path / "second/proof/inventory.csv").status.tolist() == [
        "verified",
        "outside_scope",
    ]
