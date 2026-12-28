"""Read-only morning check, independent of individual paper jobs and their caches."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from zoneinfo import ZoneInfo

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"


def _job_params(job: dict) -> dict[str, str]:
    env = job.get("env") or {}
    if env:
        return env
    params = job.get("with") or {}
    if not params:
        return {}
    return {
        "DEFAULT_BOOK": params.get("book", ""),
        "BOOK": params.get("book", ""),
        "PROFILE": params.get("profile", ""),
        "LEDGER_TAG": params.get("ledger_tag", ""),
        "LEDGER_ASSET": params.get("ledger_asset", ""),
        "RUNTIME_TAG": params.get("runtime_tag", ""),
        "RUNTIME_SHA": params.get("runtime_sha", ""),
    }


def ledger_inventory():
    for path in sorted(WORKFLOWS.glob("daily_paper*.yml")):
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        jobs = doc.get("jobs") if isinstance(doc, dict) else None
        if not isinstance(jobs, dict):
            continue
        for job in jobs.values():
            env = _job_params(job)
            if env.get("LEDGER_TAG"):
                yield path.name, env["DEFAULT_BOOK"], env["LEDGER_TAG"], env["LEDGER_ASSET"]


def runtime_pins():
    paths = [*sorted(WORKFLOWS.glob("daily_paper*.yml")), WORKFLOWS / "c2_premarket_gapguard.yml"]
    for path in paths:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        jobs = doc.get("jobs") if isinstance(doc, dict) else None
        if not isinstance(jobs, dict):
            continue
        for job in jobs.values():
            env = _job_params(job)
            if env.get("LEDGER_TAG") or env.get("RUNTIME_TAG"):
                yield path.name, env["RUNTIME_TAG"], env["RUNTIME_SHA"]


def check_pins(pins, remote: str) -> list[str]:
    # Annotated tags include both the tag object and its peeled commit.
    refs = {ref: sha for sha, ref in (line.split() for line in remote.splitlines() if line)}
    errors = []
    seen = set()
    for filename, tag, expected in pins:
        ref = "refs/tags/" + tag
        actual = refs.get(ref + "^{}", refs.get(ref))
        if tag in seen:
            errors.append(f"{filename}: duplicate runtime tag {tag}")
        seen.add(tag)
        if actual is None:
            errors.append(f"{filename}: missing runtime tag {tag}")
        elif actual != expected:
            errors.append(f"{filename}: {tag} resolves to {actual}, expected {expected}")
    return errors or ([] if seen else ["no scheduled runtime pins"])


def verify_runtime_tags() -> int:
    pins = list(runtime_pins())
    refs = subprocess.check_output(
        ["git", "ls-remote", "--tags", "origin", "refs/tags/paper-*"],
        timeout=45, text=True,
    )
    errors = check_pins(pins, refs)
    for error in errors:
        print(f"::error::{error}")
    print(f"Checked {len(pins)} stable runtimes, {len(errors)} errors")
    return int(bool(errors))


def previous_session(calendar, today: date) -> date:
    flags: dict[date, str] = {}
    for row in calendar:
        raw_d = str(row["cal_date"]).strip()
        if len(raw_d) != 8 or not raw_d.isdigit():
            raise ValueError(f"Invalid SSE calendar date {raw_d!r}")
        day = date.fromisoformat(f"{raw_d[:4]}-{raw_d[4:6]}-{raw_d[6:8]}")
        flag = str(row["is_open"])
        if flag not in {"0", "1"} or flags.setdefault(day, flag) != flag:
            raise ValueError(f"Invalid SSE calendar for {day}")
    day = today - timedelta(days=1)
    while flags.get(day) == "0":
        day -= timedelta(days=1)
    if flags.get(day) != "1":
        raise ValueError(f"Incomplete SSE calendar at {day}")
    return day


def check_asset(release, name: str, expected: date, today: date) -> str:
    assets = [a for a in release["assets"] if a["name"] == name]
    if len(assets) != 1 or release["draft"]:
        raise ValueError("missing published backup")
    asset = assets[0]
    if (asset["state"] != "uploaded" or asset["size"] <= 0
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", asset.get("digest") or "")):
        raise ValueError("invalid backup metadata")
    day = date.fromisoformat(asset.get("label") or "")
    if not expected <= day <= today:
        raise ValueError(f"backup through {day}, expected {expected}")
    return day.isoformat()


def github(path):
    return json.loads(subprocess.check_output(
        ["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"], timeout=45, text=True,
    ))


def main():
    import tushare

    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    cal = tushare.pro_api(os.environ["TUSHARE_TOKEN"], timeout=45).trade_cal(
        exchange="SSE", start_date=(today - timedelta(days=35)).strftime("%Y%m%d"),
        end_date=(today - timedelta(days=1)).strftime("%Y%m%d"), fields="cal_date,is_open",
    )
    expected = previous_session(cal.to_dict("records"), today)
    enabled = {w["path"] for w in github("actions/workflows?per_page=100")["workflows"] if w["state"] == "active"}
    lines = [f"## 模拟账本检查 · 上一交易日 {expected}", "", "| 账本 | Release | 结算日或异常 |", "|---|---|---|"]
    failed = bool(verify_runtime_tags())
    for filename, book, tag, asset in ledger_inventory():
        try:
            if f".github/workflows/{filename}" not in enabled:
                raise ValueError("workflow disabled or missing")
            status = check_asset(github(f"releases/tags/{tag}"), asset, expected, today)
        except (ValueError, KeyError, subprocess.SubprocessError) as exc:
            status = str(exc)
            failed = True
            print(f"::error::{book} {status}")
        lines.append(f"| `{book}` | `{tag}` | {status} |")
    summary = "\n".join(lines) + "\n"
    print(summary)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(summary)
    return int(failed or len(lines) == 4)


if __name__ == "__main__":
    raise SystemExit(verify_runtime_tags() if sys.argv[1:] == ["--runtime-only"] else main())
