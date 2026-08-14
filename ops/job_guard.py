#!/usr/bin/env python3
from __future__ import annotations

"""Persist scheduler job state, bound runtime, and surface interrupted jobs."""

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ops.run_with_timeout import TIMEOUT_EXIT_CODE, run_with_timeout


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".writing")
    temporary.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _pid_alive(value: Any) -> bool:
    try:
        pid = int(value)
        if pid <= 0:
            return False
        os.kill(pid, 0)
    except (TypeError, ValueError, ProcessLookupError):
        return False
    except PermissionError:
        return True
    return True


def _alert_path(alert_dir: Path, job: str, trade_date: str) -> Path:
    return alert_dir / f"scheduler_{job}_{trade_date.replace('-', '')}.json"


def _write_alert(
    alert_dir: Path,
    *,
    job: str,
    trade_date: str,
    stage: str,
    message: str,
    log_file: str,
) -> Path:
    path = _alert_path(alert_dir, job, trade_date)
    _write_json_atomic(path, {
        "status": "OPEN",
        "job": job,
        "trade_date": trade_date,
        "stage": stage,
        "message": message,
        "log": log_file,
        "updated_at": _now(),
    })
    return path


def run_guarded_job(
    command: list[str],
    *,
    job: str,
    trade_date: str,
    state_file: Path,
    alert_dir: Path,
    log_file: str,
    timeout_seconds: float,
) -> int:
    previous = _read_json(state_file)
    if previous.get("status") == "RUNNING":
        if _pid_alive(previous.get("pid")):
            print(
                f"{job} scheduler job already running "
                f"(pid={previous.get('pid')}, trade_date={previous.get('trade_date')})",
                flush=True,
            )
            return 0
        previous_date = str(previous.get("trade_date") or trade_date)
        _write_alert(
            alert_dir,
            job=job,
            trade_date=previous_date,
            stage="INTERRUPTED",
            message=f"{job} scheduler job was interrupted before recording a terminal state",
            log_file=str(previous.get("log") or log_file),
        )

    started_at = _now()
    _write_json_atomic(state_file, {
        "schema_version": "scheduler_job/1.0",
        "job": job,
        "trade_date": trade_date,
        "status": "RUNNING",
        "pid": os.getpid(),
        "started_at": started_at,
        "log": log_file,
        "command": command,
    })
    try:
        return_code = run_with_timeout(command, timeout_seconds=timeout_seconds)
    except BaseException as exc:
        _write_json_atomic(state_file, {
            "schema_version": "scheduler_job/1.0",
            "job": job,
            "trade_date": trade_date,
            "status": "FAILED",
            "started_at": started_at,
            "finished_at": _now(),
            "error": type(exc).__name__,
            "log": log_file,
        })
        _write_alert(
            alert_dir,
            job=job,
            trade_date=trade_date,
            stage="GUARD_EXCEPTION",
            message=f"{job} scheduler guard failed: {type(exc).__name__}",
            log_file=log_file,
        )
        raise

    status = "COMPLETE" if return_code == 0 else "TIMEOUT" if return_code == TIMEOUT_EXIT_CODE else "FAILED"
    _write_json_atomic(state_file, {
        "schema_version": "scheduler_job/1.0",
        "job": job,
        "trade_date": trade_date,
        "status": status,
        "started_at": started_at,
        "finished_at": _now(),
        "return_code": return_code,
        "log": log_file,
    })
    alert_path = _alert_path(alert_dir, job, trade_date)
    if return_code == 0:
        alert = _read_json(alert_path)
        if alert.get("status") == "OPEN":
            alert.update({"status": "RECOVERED", "recovered_at": _now()})
            _write_json_atomic(alert_path, alert)
    else:
        _write_alert(
            alert_dir,
            job=job,
            trade_date=trade_date,
            stage=status,
            message=f"{job} scheduler job ended with {status} (exit={return_code})",
            log_file=log_file,
        )
    return return_code


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job", required=True)
    parser.add_argument("--trade-date", required=True)
    parser.add_argument("--state-file", required=True, type=Path)
    parser.add_argument("--alert-dir", required=True, type=Path)
    parser.add_argument("--log-file", required=True)
    parser.add_argument("--timeout", required=True, type=float, dest="timeout_seconds")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("a command is required after --")
    return run_guarded_job(
        command,
        job=args.job,
        trade_date=args.trade_date,
        state_file=args.state_file,
        alert_dir=args.alert_dir,
        log_file=args.log_file,
        timeout_seconds=args.timeout_seconds,
    )


if __name__ == "__main__":
    raise SystemExit(main())
