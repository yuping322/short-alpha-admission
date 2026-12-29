"""Run every missing rehearsal as a full daily job before the requested date.

Executed from the workflow commit. The working tree remains the checked tag.
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pandas as pd


def intervening(last: date, target: date, frame: pd.DataFrame) -> list[str]:
    if target < last:
        raise ValueError("Cannot insert a session behind a committed ledger")
    days = pd.to_datetime(frame["trade_date"], errors="raise").dt.date
    flags = pd.to_numeric(frame["is_open"], errors="raise")
    if days.duplicated().any() or not flags.isin([0, 1]).all():
        raise ValueError("Invalid SSE calendar")
    calendar = dict(zip(days, flags))
    missing = []
    for n in range(1, (target - last).days):
        day = last + timedelta(days=n)
        if day not in calendar:
            raise ValueError(f"Incomplete SSE calendar at {day}")
        if calendar[day]:
            missing.append(day.isoformat())
    return missing


def gap_dates(last: date, target: date) -> list[str]:
    if target < last:
        raise ValueError("Refusing to rewind the paper ledger")
    if (target - last).days <= 1:
        return []
    path = Path("data/tushare/trade_cal/all.parquet")
    if path.is_file():
        try:
            return intervening(last, target, pd.read_parquet(path, columns=["trade_date", "is_open"]))
        except (ValueError, OSError, KeyError):
            pass
    import tushare

    pro = tushare.pro_api(os.environ["TUSHARE_TOKEN"], timeout=30)
    for attempt in range(3):
        try:
            frame = pro.trade_cal(
                exchange="SSE", start_date=last.strftime("%Y%m%d"),
                end_date=target.strftime("%Y%m%d"), fields="cal_date,is_open",
            ).rename(columns={"cal_date": "trade_date"})
            return intervening(last, target, frame)
        except Exception:
            if attempt == 2:
                raise
            time.sleep(5)
    raise RuntimeError("Missing calendar")


def replay(book: Path, days: list[str], *, skip_etf: bool) -> None:
    env = os.environ
    runner_env = dict(env, GITHUB_SHA=env["RUNTIME_SHA"])
    runner_env.pop("GH_TOKEN", None)
    for day in days:
        with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            print(f"### {day} · 补跑，仅计模拟账务，不计前瞻", file=summary)
        cmd = [sys.executable, "scripts/run_daily_paper_ci.py", "--profile", env["PROFILE"],
               "--book", env["BOOK"], "--date", day]
        if skip_etf:
            cmd.append("--skip-etf")
        subprocess.run(cmd, env=runner_env, check=True, timeout=7200)
        if json.loads((book / "state.json").read_text(encoding="utf-8"))["last_trade_date"] != day:
            raise RuntimeError(f"Gap day did not settle: {day}")
        # Checkpoint before proceeding, so a later outage does not lose this day.
        subprocess.run(["bash", ".github/scripts/paper_ledger.sh", "backup", day], check=True, timeout=300)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("target", type=date.fromisoformat)
    parser.add_argument("--skip-etf", action="store_true")
    args = parser.parse_args()
    env = os.environ
    if env["BOOK"] != env["DEFAULT_BOOK"]:
        raise ValueError("Only scheduled rehearsal books can publish catch-up receipts")
    book = Path("var/short_alpha_review/paper") / env["BOOK"]
    last = date.fromisoformat(json.loads((book / "state.json").read_text(encoding="utf-8"))["last_trade_date"])
    replay(book, gap_dates(last, args.target), skip_etf=args.skip_etf)


if __name__ == "__main__":
    main()
