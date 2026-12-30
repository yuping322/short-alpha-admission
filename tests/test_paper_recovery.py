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


def test_after_close_gate_and_multiple_missed_dates(monkeypatch):
    from datetime import datetime
    from scripts.settle_paper_gap import intervening
    import pandas as pd

    dates = [date(2026, 12, n) for n in range(24, 30)]
    calendar = [{"cal_date": d.strftime("%Y%m%d"), "is_open": int(d.weekday() < 5)} for d in dates]
    assert recovery.expected_session(calendar, datetime(2026, 12, 28, 19, 59)) == dates[1]
    assert recovery.expected_session(calendar, datetime(2026, 12, 28, 20)) == dates[4]
    frame = pd.DataFrame(calendar).rename(columns={"cal_date": "trade_date"})
    assert intervening(dates[0], dates[-1], frame) == ["2026-12-25", "2026-12-28"]
    with pytest.raises(ValueError):
        intervening(dates[0], dates[-1], frame.drop(index=4))
    with pytest.raises(ValueError):
        intervening(dates[-1], dates[0], frame)
    asset = dict(name="state", size=20, state="uploaded", digest="sha256:" + "a" * 64, label="2026-12-24")
    release = {"assets": [asset], "draft": False}
    monkeypatch.setattr(recovery, "github", lambda p: release if "releases/" in p else {"workflow_runs": []})
    monkeypatch.setenv("APPLY", "false")
    args = ("daily_paper.yml", "tag", "state", dates[1], dates[4], dates[5])
    eligible = {d for d in dates if d.weekday() < 5}
    assert recovery.recover(*args, eligible=eligible) == "would dispatch"
    asset["label"] = "2026-12-26"
    with pytest.raises(ValueError):
        recovery.recover(*args, eligible=eligible)


def test_replay_checkpoints_in_order_and_stops_on_error(tmp_path, monkeypatch):
    import json
    from scripts import settle_paper_gap

    for name in ("PROFILE", "BOOK", "RUNTIME_SHA", "GH_TOKEN"):
        monkeypatch.setenv(name, "test")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    calls = []
    days = ["2026-12-25", "2026-12-28", "2026-12-29"]

    def run(cmd, **kw):
        if cmd[0] == "bash":
            calls.append(("backup", cmd[-1]))
        else:
            assert "GH_TOKEN" not in kw["env"]
            assert cmd[-1] == "--skip-etf"
            day = cmd[cmd.index("--date") + 1]
            calls.append(("run", day))
            if day == days[0]:
                (tmp_path / "state.json").write_text(json.dumps({"last_trade_date": day}))

    monkeypatch.setattr(settle_paper_gap.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="did not settle"):
        settle_paper_gap.replay(tmp_path, days, skip_etf=True)
    assert calls == [("run", days[0]), ("backup", days[0]), ("run", days[1])]


def test_early_crons_preserve_a_morning_window_even_with_long_delays():
    from pathlib import Path
    import yaml

    doc = yaml.safe_load(Path(".github/workflows/c2_premarket_gapguard.yml").read_text())
    starts = []
    for row in doc[True]["schedule"]:
        minute, hour, _, _, dow = row["cron"].split()
        starts.append((int(hour) + 8 - (24 if dow == "0-4" else 0)) * 60 + int(minute))
    for delay in range(0, 14 * 60 + 1, 5):
        assert any(246 <= start + delay <= 550 for start in starts)


def test_verify_dispatches_rechecks_only_unpublished_backups(monkeypatch):
    checks = []
    waits = []
    expected = date(2026, 12, 29)

    def github(path):
        checks.append(path)
        ready = path.endswith("/a") or (path.endswith("/b") and checks.count(path) > 1)
        return {"assets": [{"name": "state", "size": 20, "state": "uploaded",
                             "digest": "sha256:" + "a" * 64,
                             "label": str(expected) if ready else "2026-12-28"}], "draft": False}

    monkeypatch.setattr(recovery, "github", github)
    monkeypatch.setattr(recovery.time, "sleep", waits.append)
    pending = {book: (book, "state") for book in ("a", "b", "c")}
    errors = recovery.verify_dispatches(pending, expected, expected)
    assert list(errors) == ["c"] and "2026-12-28" in errors["c"]
    assert [checks.count(f"releases/tags/{book}") for book in "abc"] == [1, 2, 11]
    assert waits == [60] * 10
