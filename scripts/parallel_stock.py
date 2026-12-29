"""Isolated 20261229 paper cohort. No approval, cutover, or legacy ledger access."""

import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from scripts.run_daily_paper_ci import ensure_trade_calendar_bootstrapped
from short_alpha_admission.paper.evidence import session_artifact_issues

PROFILES = {"40": "live_pure_equity_v0140", "42": "live_pure_equity_v0142"}


def closed_day(calendar, now):
    dates = pd.to_datetime(calendar.trade_date, errors="raise").dt.normalize()
    end = pd.Timestamp(now.date()) - pd.Timedelta(days=int(now.hour < 20))
    if dates.hasnans or dates.duplicated().any() or not dates.eq(end).any():
        raise ValueError("Incomplete settlement calendar")
    flags = pd.to_numeric(calendar.is_open, errors="raise")
    if not flags.isin([0, 1]).all():
        raise ValueError("Invalid calendar flags")
    return dates[(dates <= end) & flags.eq(1)].max().date().isoformat()


def verify(root, day, book, profile, sha, *, latest=True):
    def read(file):
        return json.loads(file.read_text(encoding="utf-8"))

    if latest and read(root / "state.json")["last_trade_date"] != day:
        raise ValueError("Incorrect checkpoint date")
    session = root / "sessions" / f"trade_date={day}"
    manifest = read(session / "manifest.json")
    expected = dict(
        run_id=book,
        runtime_config_id=profile,
        trade_date=day,
        code_revision=sha,
        status="COMPLETE",
        book_kind="REHEARSAL",
        account_execution="netted_shares_v1",
    )
    for key, value in expected.items():
        if manifest.get(key) != value:
            raise ValueError(f"Wrong {key} for {book} {day}")
    issues = session_artifact_issues(session, manifest, require_forward_context=False)
    if issues or not (session / "paper_report.html").is_file():
        raise ValueError(f"Invalid session {day} {issues[:2]}")


def main():
    line = os.environ["LINE"]
    profile = PROFILES[line]
    book = f"parallel_stock_{line}_20261229_r1"
    sha = os.environ["PIN"]
    root = Path("var/short_alpha_review/paper") / book
    last = os.environ["LAST"]
    if os.environ["BOOK"] != book:
        raise ValueError("Unexpected account")
    if last:
        verify(root, last, book, profile, sha)
    elif root.exists():
        raise ValueError("Refusing to reuse a book")

    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    calendar = ensure_trade_calendar_bootstrapped(
        Path("data"), trade_date=now.date().isoformat()
    )
    cal = pd.read_parquet(calendar, columns=["trade_date", "is_open"])
    day = closed_day(cal, now)
    if day < last:
        raise ValueError("Ledger would rewind")
    if last != day:
        subprocess.run(
            [
                sys.executable,
                "scripts/run_daily_paper_ci.py",
                "--profile",
                profile,
                "--book",
                book,
                "--date",
                day,
                "--skip-etf",
            ],
            check=True,
            timeout=90 * 60,
            env={**os.environ, "GITHUB_SHA": sha},
        )
        dates = pd.to_datetime(cal.trade_date).dt.strftime("%Y-%m-%d")
        if last:
            for date in dates[
                (dates > last) & (dates < day) & pd.to_numeric(cal.is_open).eq(1)
            ]:
                verify(root, date, book, profile, sha, latest=False)
        verify(root, day, book, profile, sha)
        if not (Path("var/daily_reports") / f"daily_report_{day}.md").is_file():
            raise ValueError("Missing daily report")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
        print(
            f"\n## 股票 {line} · 并行一代 · {day}\n\n模拟演练 {book} · {sha[:12]} · "
            f"{'已核验，未重复记账' if last == day else '结算完成'}",
            file=out,
        )
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        print(f"day={day}", file=out)


if __name__ == "__main__":
    main()
