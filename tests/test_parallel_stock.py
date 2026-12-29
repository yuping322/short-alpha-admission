import json
from datetime import datetime

import pandas as pd
import pytest

from scripts import parallel_stock as ps


def test_closed_day_holidays_and_missing_dates():
    cal = pd.DataFrame(
        {
            "trade_date": [
                "2026-12-31",
                "2027-01-01",
                "2027-01-02",
                "2027-01-03",
                "2027-01-04",
            ],
            "is_open": [1, 0, 0, 0, 1],
        }
    )
    assert ps.closed_day(cal, datetime(2027, 1, 4, 19)) == "2026-12-31"
    assert ps.closed_day(cal, datetime(2027, 1, 4, 20)) == "2027-01-04"
    with pytest.raises(ValueError):
        ps.closed_day(cal, datetime(2027, 1, 5, 21))


@pytest.mark.parametrize("line", ["40", "42"])
def test_parallel_separation_retry_and_restore(tmp_path, monkeypatch, line):
    monkeypatch.chdir(tmp_path)
    day = "2026-12-28"
    book = f"parallel_stock_{line}_20261229_r1"
    for key, value in dict(
        BOOK=book,
        LINE=line,
        PIN="abc",
        LAST="",
        GITHUB_OUTPUT="out",
        GITHUB_STEP_SUMMARY="summary",
    ).items():
        monkeypatch.setenv(key, value)
    calendar = tmp_path / "cal.parquet"
    pd.DataFrame({"trade_date": [day], "is_open": [1]}).to_parquet(calendar)
    monkeypatch.setattr(
        ps, "ensure_trade_calendar_bootstrapped", lambda *a, **kw: calendar
    )
    monkeypatch.setattr(ps, "closed_day", lambda *a: day)
    monkeypatch.setattr(ps, "session_artifact_issues", lambda *a, **kw: [])
    root = tmp_path / "var/short_alpha_review/paper" / book
    calls = []

    def settle(cmd, **kwargs):
        assert cmd[cmd.index("--book") + 1] == book
        calls.append(day)
        session = root / "sessions" / f"trade_date={day}"
        session.mkdir(parents=True)
        (root / "state.json").write_text(json.dumps({"last_trade_date": day}))
        (session / "manifest.json").write_text(
            json.dumps(
                dict(
                    run_id=book,
                    runtime_config_id=ps.PROFILES[line],
                    trade_date=day,
                    status="COMPLETE",
                    code_revision="abc",
                    book_kind="REHEARSAL",
                    account_execution="netted_shares_v1",
                )
            )
        )
        (session / "paper_report.html").touch()
        reports = tmp_path / "var/daily_reports"
        reports.mkdir(exist_ok=True)
        (reports / f"daily_report_{day}.md").touch()

    monkeypatch.setattr(ps.subprocess, "run", settle)
    ps.main()
    with pytest.raises(ValueError, match="reuse"):
        ps.main()
    monkeypatch.setenv("LAST", day)
    ps.main()
    day = "2026-12-29"
    ps.main()
    assert calls == ["2026-12-28", day]
    monkeypatch.setenv("LAST", day)
    monkeypatch.setenv("PIN", "wrong")
    with pytest.raises(ValueError, match="code_revision"):
        ps.main()
