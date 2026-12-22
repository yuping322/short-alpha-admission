"""Restore SPEAR's full 60-session announcement window, without touching a paper book."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys

from short_alpha_admission.refresh import DailyRefresh
from short_alpha_admission.refresh.receipts import receipt_for
from short_alpha_admission_extensions.commands.data_refresh import _completed_open_dates
from short_alpha_admission_extensions.data_sources.refresh_sources import TushareDailySource


def warm_window(root: Path, day: str, refresher: DailyRefresh) -> dict:
    data = root / "data"
    dates = sorted(set(_completed_open_dates(data, day)))[-60:]
    if len(dates) != 60 or dates[-1] != day:
        raise ValueError(f"Need 60 completed SSE sessions through {day}")
    receipts = data / "source_publish_times.json"
    ledger = json.loads(receipts.read_text()) if receipts.is_file() else {}
    fetched = 0
    rows = 0
    for session in dates:
        overlay = data / "daily_refresh" / "repurchase" / f"trade_date={session}.parquet"
        receipt = receipt_for(ledger, "repurchase", session) or {}
        if not overlay.is_file() or receipt.get("status") not in {"PASS", "WARN"}:
            result = refresher.run(session, datasets=("repurchase",), publish=True)
            # A sparse feed can be blocked even when the overall refresh is ready.
            if result.source_status["status"].tolist() not in (["PASS"], ["WARN"]):
                raise RuntimeError(f"Repurchase source failed on {session}")
            ledger = json.loads(receipts.read_text())
            receipt = receipt_for(ledger, "repurchase", session) or {}
            if not overlay.is_file() or receipt.get("status") not in {"PASS", "WARN"}:
                raise RuntimeError(f"Missing repurchase publication on {session}")
            fetched += 1
        rows += int(receipt["row_count"])
    return {"first": dates[0], "last": day, "sessions": len(dates), "refreshed": fetched, "rows": rows}


def main() -> None:
    import tushare
    from run_daily_paper_ci import ensure_trade_calendar_bootstrapped

    root = Path.cwd()
    day = sys.argv[1]
    ensure_trade_calendar_bootstrapped(root / "data", trade_date=day)
    source = TushareDailySource(tushare.pro_api(os.environ["TUSHARE_TOKEN"], timeout=45))
    result = warm_window(root, day, DailyRefresh(root, source))
    message = f"SPEAR repurchase history · {json.dumps(result)}"
    print(message)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as out:
            print(message, file=out)


if __name__ == "__main__":
    main()
