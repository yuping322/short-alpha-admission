"""Dispatch missing after-close rehearsals from verified backups. Never initialize."""
from __future__ import annotations

import os
import subprocess
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from scripts.check_paper_ledgers import (
    check_asset, github, ledger_inventory, previous_session, verify_runtime_tags,
)


def needs_recovery(release: dict, asset: str, previous: date, expected: date, today: date) -> bool:
    # Without full calendar evidence, permit only the immediately preceding session.
    through = date.fromisoformat(check_asset(release, asset, previous, today))
    if previous < through < expected:
        raise ValueError(f"Non-session backup label {through}")
    return through == previous


def recover(filename: str, tag: str, asset: str, previous: date, expected: date, today: date,
            *, eligible: set[date] | None = None) -> str:
    release = github(f"releases/tags/{tag}")
    if eligible:
        through = date.fromisoformat(check_asset(release, asset, min(eligible), today))
        if through not in eligible or through > expected:
            raise ValueError(f"Invalid backup date {through}")
        # The daily workflow publishes every intervening session first.
        if through == expected:
            return "current"
    elif not needs_recovery(release, asset, previous, expected, today):
        return "current"
    runs = github(f"actions/workflows/{filename}/runs?branch=main&per_page=10")
    if any(run["status"] != "completed" for run in runs["workflow_runs"]):
        return "already running"
    if os.environ.get("APPLY") != "true":
        return "would dispatch"
    subprocess.run(
        ["gh", "workflow", "run", filename, "--ref", "main", "-f", f"trade_date={expected}"],
        check=True, timeout=45,
    )
    return "dispatched for verification by paper_ledger_health"


def expected_session(calendar, now: datetime) -> date:
    # Same 20:00 Shanghai data-availability gate as the pinned daily workflows.
    cutoff = now.date() + timedelta(days=int(now.hour >= 20))
    return previous_session(calendar, cutoff)


def main() -> int:
    import tushare

    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    if verify_runtime_tags():
        return 1
    today = now.date()
    pro = tushare.pro_api(os.environ["TUSHARE_TOKEN"], timeout=30)
    for attempt in range(3):
        try:
            calendar = pro.trade_cal(
                exchange="SSE", start_date=(today - timedelta(days=40)).strftime("%Y%m%d"),
                end_date=today.strftime("%Y%m%d"), fields="cal_date,is_open",
            ).to_dict("records")
            expected = expected_session(calendar, now)
            previous = previous_session(calendar, expected)
            eligible = {datetime.strptime(str(r["cal_date"]), "%Y%m%d").date()
                        for r in calendar if str(r["is_open"]) == "1"}
            break
        except Exception:
            if attempt == 2:
                raise
            time.sleep(5 * (attempt + 1))
    enabled = {w["path"] for w in github("actions/workflows?per_page=100")["workflows"]
               if w["state"] == "active"}
    lines = [f"## Paper catch-up · {expected}"]
    failed = False
    for filename, book, tag, asset in ledger_inventory():
        try:
            if f".github/workflows/{filename}" not in enabled:
                raise ValueError("workflow disabled or missing")
            status = recover(filename, tag, asset, previous, expected, today, eligible=eligible)
            if status.startswith("dispatched"):
                time.sleep(12)  # stagger provider requests
        except (KeyError, ValueError, subprocess.SubprocessError) as exc:
            status = str(exc)
            print(f"::error::{book} {status}")
            failed = True
        lines.append(f"- {book} · {status}")
    summary = "\n".join(lines)
    print(summary)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as out:
            print(summary, file=out)
    return int(failed or len(lines) == 1)


if __name__ == "__main__":
    raise SystemExit(main())
