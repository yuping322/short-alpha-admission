from datetime import datetime, timedelta
import importlib.util
import json
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("window", ROOT / ".github/scripts/c2_window.py")
window = importlib.util.module_from_spec(spec)
spec.loader.exec_module(window)


@pytest.fixture
def clock(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for key in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY", "RUNNER_TEMP"):
        monkeypatch.setenv(key, str(tmp_path if key == "RUNNER_TEMP" else tmp_path / key))
    for key in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"):
        monkeypatch.setenv(key, "test")
    monkeypatch.setenv("DAY", "2026-12-28")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    current = [datetime.fromisoformat("2026-12-28T06:50:00+08:00")]

    def advance(seconds):
        current[0] += timedelta(seconds=seconds)

    monkeypatch.setattr(window, "now", lambda: current[0])
    monkeypatch.setattr(window.time, "sleep", advance)
    return current


def test_probe_waits_and_retries(clock, monkeypatch):
    job = yaml.safe_load((ROOT / ".github/workflows/c2_premarket_gapguard.yml").read_text())
    guard = job["jobs"]["c2-gapguard"]
    assert guard["timeout-minutes"] > 320
    assert "delta > 19200" in guard["steps"][2]["run"]
    calls = []

    def attempt(day, timeout):
        calls.append(clock[0].isoformat())
        done = len(calls) == 2
        return done, dict(checked_at=calls[-1], trade_date=day, review_only=False,
                          action="BUY_159915" if done else "PENDING_0925_OPEN"), "result"

    monkeypatch.setattr(window, "attempt", attempt)
    assert window.main() == 0
    assert calls == ["2026-12-28T09:26:00+08:00", "2026-12-28T09:26:10+08:00"]
    assert Path("GITHUB_OUTPUT").read_text() == "timely=yes\n"


@pytest.mark.parametrize("case", ["manual", "timeout", "pending", "failed", "wrong_day"])
def test_only_complete_scheduled_result_is_cacheable(clock, monkeypatch, case):
    if case == "manual":
        monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
        monkeypatch.setenv("REQ_DATE", "2026-12-28")
        clock[0] = clock[0].replace(hour=9, minute=26)

    def attempt(day, timeout):
        start = clock[0].isoformat()
        if case == "timeout":
            clock[0] = clock[0].replace(hour=9, minute=30)
        return case != "failed", dict(checked_at=start, review_only=False,
            trade_date="2026-12-25" if case == "wrong_day" else day,
            action="PENDING_0925_OPEN" if case == "pending" else "PARK_511260"), "result"

    monkeypatch.setattr(window, "attempt", attempt)
    assert window.main() == (0 if case == "manual" else 1)
    assert json.loads(Path("var/c2_premarket/c2_decision.json").read_text())["review_only"]
    assert not Path("c2-on-time").exists()
    assert not Path("GITHUB_OUTPUT").exists()
