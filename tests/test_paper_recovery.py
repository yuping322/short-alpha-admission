from datetime import date

import pytest

from scripts import recover_paper_ledgers as recovery


def test_dispatch_only_one_missing_session(monkeypatch):
    asset = dict(name="state", size=20, state="uploaded", digest="sha256:" + "a" * 64, label="2026-12-24")
    release = {"assets": [asset], "draft": False}
    runs = {"workflow_runs": []}
    monkeypatch.setattr(recovery, "github", lambda path: release if path.startswith("releases/") else runs)
    calls = []
    monkeypatch.setattr(recovery.subprocess, "run", lambda args, **kw: calls.append(args))
    args = ("daily_paper.yml", "tag", "state", *(date(2026, 12, i) for i in (24, 25, 26)))
    monkeypatch.setenv("APPLY", "false")
    assert recovery.recover(*args) == "would dispatch"
    monkeypatch.setenv("APPLY", "true")
    runs["workflow_runs"].append({"status": "queued"})
    assert recovery.recover(*args) == "already running"
    runs["workflow_runs"].clear()
    asset["label"] = "2026-12-25"
    assert recovery.recover(*args) == "current"
    asset["label"] = "2026-12-23"
    with pytest.raises(ValueError):
        recovery.recover(*args)
    asset["label"] = "2026-12-24"
    assert recovery.recover(*args).startswith("dispatched")
    assert calls == [["gh", "workflow", "run", "daily_paper.yml", "--ref", "main", "-f", "trade_date=2026-12-25"]]
