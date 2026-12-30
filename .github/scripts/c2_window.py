"""GitHub-only scheduler for the pinned C2 CLI. Never publish an unverified attempt."""
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

SH = ZoneInfo("Asia/Shanghai")
ACTIONS = {"BUY_159915", "SKIP_GAP_GUARD", "PARK_511260", "PARK_511360"}


def now():
    return datetime.now(SH)


def append(key, message):
    with open(os.environ[key], "a", encoding="utf-8") as stream:
        print(message, file=stream)


def attempt(day, timeout):
    with TemporaryDirectory() as scratch:
        path = Path(scratch) / "decision.json"
        try:
            result = subprocess.run(
                [sys.executable, "scripts/run_c2_premarket_gapguard.py", "--date", day,
                 "--output-json", str(path), "--output-md", str(path.with_suffix(".md"))],
                env={**os.environ, "GITHUB_STEP_SUMMARY": ""},
                timeout=timeout, capture_output=True, text=True,
            )
        except subprocess.TimeoutExpired:
            return False, None, "C2 data fetch timed out"
        if not path.exists():
            closed = result.returncode == 0 and f"Closed SSE session {day}." in result.stdout
            detail = next((line for line in result.stderr.splitlines()
                           if line.startswith("RuntimeError: C2 missing ")), "C2 data fetch failed")
            return closed, None, "SSE closed" if closed else detail
        return result.returncode == 0, json.loads(path.read_text()), path.with_suffix(".md").read_text()


def main():
    scheduled = os.environ["GITHUB_EVENT_NAME"] == "schedule"
    day = os.environ["DAY"] if scheduled else os.getenv("REQ_DATE") or os.environ["DAY"]
    target = datetime.fromisoformat(day + "T09:26:00").replace(tzinfo=SH)
    cutoff = target + timedelta(minutes=4)
    if scheduled:
        time.sleep(max(0, (target - now()).total_seconds()))
    number = 0
    while True:
        number += 1
        remaining = (cutoff - now()).total_seconds()
        timeout = min(60, max(1, remaining - 2)) if scheduled and remaining > 0 else 120
        ok, data, md = attempt(day, timeout)
        end = now()
        if ok and data is None:
            append("GITHUB_STEP_SUMMARY", f"{day} SSE closed. Skipped.")
            return 0
        valid = bool(ok and data and data.get("action") in ACTIONS and data.get("trade_date") == day)
        if valid or not scheduled or (cutoff - end).total_seconds() <= 13:
            break
        reason = data.get("action", "invalid result") if data else md
        print(f"C2 attempt {number} incomplete ({reason}), retrying in 10s", flush=True)
        time.sleep(10)

    if not data:
        print(f"::error::{md}. No usable C2 result after {number} attempts.")
        append("GITHUB_STEP_SUMMARY", md + ". No usable result.")
        return 1
    start = datetime.fromisoformat(data["checked_at"])
    timely = (scheduled and valid and data.get("review_only") is False
              and start.tzinfo is not None and target <= start <= end < cutoff)
    data.update(completed_at=end.isoformat(), review_only=not timely, attempts=number)
    if scheduled and not timely:
        print(f"::error::C2 {day} missed its 09:26–09:30 window or returned incomplete data ({data.get('action')}).")
    if not timely:
        md = "**仅供复盘，不计入盘前成功或前瞻。**\n\n" + md
    dest = Path("var/c2_premarket/c2_decision.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    dest.with_suffix(".md").write_text(md)
    append("GITHUB_STEP_SUMMARY", md + f"\nCompleted {end.isoformat()} · attempts {number}")
    if timely:
        link = "{GITHUB_SERVER_URL}/{GITHUB_REPOSITORY}/actions/runs/{GITHUB_RUN_ID}".format_map(os.environ)
        (Path(os.environ["RUNNER_TEMP"]) / "c2-on-time").write_text(f"C2 on time · [result]({link})\n")
        append("GITHUB_OUTPUT", "timely=yes")
    return 0 if valid and (timely or not scheduled) else 1


if __name__ == "__main__":
    sys.exit(main())
