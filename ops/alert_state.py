#!/usr/bin/env python3
"""Close stale forward-paper alerts after a newer formal run succeeds."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path


def supersede_open_alerts(alert_dir: Path, trade_date: str, log_file: str) -> list[Path]:
    """Mark older OPEN alerts as superseded by a successful newer run."""
    current = str(trade_date)[:10]
    changed: list[Path] = []
    for path in sorted(alert_dir.glob("forward_paper_*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if payload.get("status") != "OPEN":
            continue
        alert_date = str(payload.get("trade_date", ""))[:10]
        if not alert_date or alert_date >= current:
            continue
        payload.update({
            "status": "SUPERSEDED",
            "superseded_by_trade_date": current,
            "message": f"superseded by successful formal run for {current}",
            "log": log_file,
        })
        temporary = path.with_suffix(path.suffix + ".writing")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, path)
        changed.append(path)
    return changed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--alert-dir", required=True, type=Path)
    parser.add_argument("--trade-date", required=True)
    parser.add_argument("--log-file", required=True)
    args = parser.parse_args()
    args.alert_dir.mkdir(parents=True, exist_ok=True)
    for path in supersede_open_alerts(args.alert_dir, args.trade_date, args.log_file):
        print(f"[{args.trade_date}] SUPERSEDED alert {path.name} by successful formal run")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
