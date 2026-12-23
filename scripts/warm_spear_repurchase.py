"""Restore SPEAR's full 60-session announcement window, without touching a paper book."""

from __future__ import annotations

from short_alpha_admission.infrastructure.files import canonical_json_dumps

import json
import os
from pathlib import Path
import sys

from short_alpha_admission.refresh import DailyRefresh
from short_alpha_admission.refresh.receipts import receipt_for
from short_alpha_admission_extensions.commands.data_refresh import _completed_open_dates
from short_alpha_admission_extensions.data_sources.refresh_sources import TushareDailySource


def warm_window(root: Path, day: str, refresher: DailyRefresh, sessions: int = 60) -> dict:
    data = root / "data"
    dates = sorted(set(_completed_open_dates(data, day)))[-sessions:]
    if len(dates) != sessions or dates[-1] != day:
        raise ValueError(f"Need {sessions} completed SSE sessions through {day}")
    receipts = data / "source_publish_times.json"
    ledger = json.loads(receipts.read_text(encoding="utf-8")) if receipts.is_file() else {}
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
            ledger = json.loads(receipts.read_text(encoding="utf-8"))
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
    sessions = int(sys.argv[2]) if len(sys.argv) > 2 else 60
    ensure_trade_calendar_bootstrapped(root / "data", trade_date=day)
    source = TushareDailySource(tushare.pro_api(os.environ["TUSHARE_TOKEN"], timeout=45))
    result = warm_window(root, day, DailyRefresh(root, source), sessions=sessions)
    message = f"SPEAR repurchase history · {canonical_json_dumps(result, sanitize_non_finite=True)}"
    print(message)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as out:
            print(message, file=out)


if __name__ == "__main__":
    main()
