from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pandas as pd


OPS = Path(__file__).resolve().parents[1] / "ops"
if str(OPS) not in sys.path:
    sys.path.insert(0, str(OPS))

from formal_schedule import scheduled_trade_dates
from candidate_schedule import (
    candidate_completion_error,
    candidate_sessions_exist,
    scheduled_candidate_dates,
)
from job_guard import run_guarded_job
from run_with_timeout import TIMEOUT_EXIT_CODE, run_with_timeout
from trading_day import CLOSED, OPEN, UNKNOWN, local_market_status


def test_run_with_timeout_terminates_a_process_group() -> None:
    result = run_with_timeout(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        timeout_seconds=0.05,
        terminate_grace_seconds=0.05,
    )
    assert result == TIMEOUT_EXIT_CODE


def test_job_guard_surfaces_a_previous_interrupted_run(tmp_path: Path) -> None:
    state = tmp_path / "scheduler" / "formal.json"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({
        "status": "RUNNING", "trade_date": "2026-07-24", "log": "/tmp/old.log",
    }), encoding="utf-8")

    result = run_guarded_job(
        [sys.executable, "-c", "raise SystemExit(0)"],
        job="formal",
        trade_date="2026-07-27",
        state_file=state,
        alert_dir=tmp_path / "alerts",
        log_file="/tmp/current.log",
        timeout_seconds=5,
    )

    assert result == 0
    assert json.loads(state.read_text(encoding="utf-8"))["status"] == "COMPLETE"
    alert = json.loads((tmp_path / "alerts" / "scheduler_formal_20260724.json").read_text(encoding="utf-8"))
    assert alert["status"] == "OPEN"
    assert alert["stage"] == "INTERRUPTED"


def test_job_guard_does_not_replace_a_live_running_job(tmp_path: Path) -> None:
    state = tmp_path / "scheduler" / "candidate.json"
    state.parent.mkdir(parents=True)
    original = {
        "status": "RUNNING", "trade_date": "2026-07-27", "pid": os.getpid(),
        "log": "/tmp/active.log",
    }
    state.write_text(json.dumps(original), encoding="utf-8")

    result = run_guarded_job(
        [sys.executable, "-c", "raise SystemExit(99)"],
        job="candidate",
        trade_date="2026-07-27",
        state_file=state,
        alert_dir=tmp_path / "alerts",
        log_file="/tmp/new.log",
        timeout_seconds=5,
    )

    assert result == 0
    assert json.loads(state.read_text(encoding="utf-8")) == original
    assert not (tmp_path / "alerts").exists()


def test_job_guard_persists_timeout_alert(tmp_path: Path) -> None:
    result = run_guarded_job(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        job="candidate",
        trade_date="2026-07-27",
        state_file=tmp_path / "scheduler.json",
        alert_dir=tmp_path / "alerts",
        log_file="/tmp/candidate.log",
        timeout_seconds=0.05,
    )

    assert result == TIMEOUT_EXIT_CODE
    state = json.loads((tmp_path / "scheduler.json").read_text(encoding="utf-8"))
    alert = json.loads((tmp_path / "alerts" / "scheduler_candidate_20260727.json").read_text(encoding="utf-8"))
    assert state["status"] == "TIMEOUT"
    assert alert["status"] == "OPEN"


def test_candidate_schedule_rejects_nominal_success_without_completion_manifest(tmp_path: Path) -> None:
    output_root = tmp_path / "candidate-state" / "paper"
    output_root.mkdir(parents=True)

    error = candidate_completion_error(output_root, "candidate_v1", "2026-07-29")

    assert error is not None
    assert "completion manifest missing or invalid" in error


def test_candidate_schedule_accepts_matching_zero_failure_manifest(tmp_path: Path) -> None:
    output_root = tmp_path / "candidate-state" / "paper"
    output_root.mkdir(parents=True)
    manifest = output_root.parent / "candidate-manifest-2026-07-29.json"
    manifest.write_text(json.dumps({
        "trade_date": "2026-07-29",
        "book_prefix": "candidate_v1",
        "failure_count": 0,
    }), encoding="utf-8")

    assert candidate_completion_error(output_root, "candidate_v1", "2026-07-29") is None


def test_candidate_schedule_detects_completed_shards_without_aggregate_manifest(tmp_path: Path) -> None:
    output_root = tmp_path / "candidate-state" / "paper"
    session = output_root / "candidate_v1_alpha" / "sessions" / "trade_date=2026-07-29"
    session.mkdir(parents=True)
    (session / "manifest.json").write_text(json.dumps({"status": "COMPLETE"}), encoding="utf-8")

    assert candidate_sessions_exist(output_root, "candidate_v1", "2026-07-29") is True
    assert candidate_sessions_exist(output_root, "candidate_v1", "2026-07-30") is False


def test_formal_schedule_backfills_open_gap_before_target(tmp_path: Path) -> None:
    book = tmp_path / "book"
    book.mkdir()
    (book / "book_config.json").write_text(json.dumps({
        "first_eligible_trade_date": "2026-07-23",
    }), encoding="utf-8")
    (book / "state.json").write_text(json.dumps({"last_trade_date": "2026-07-23"}), encoding="utf-8")
    calendar = tmp_path / "calendar.parquet"
    pd.DataFrame({
        "trade_date": pd.to_datetime(["2026-07-23", "2026-07-24", "2026-07-25", "2026-07-27"]),
        "is_open": [1, 1, 0, 1],
    }).to_parquet(calendar, index=False)

    assert scheduled_trade_dates(book, calendar, "2026-07-27") == ["2026-07-24", "2026-07-27"]


def test_formal_schedule_respects_first_eligible_date_for_new_book(tmp_path: Path) -> None:
    book = tmp_path / "book"
    book.mkdir()
    (book / "book_config.json").write_text(json.dumps({
        "first_eligible_trade_date": "2026-07-27",
    }), encoding="utf-8")
    calendar = tmp_path / "calendar.parquet"
    pd.DataFrame({
        "trade_date": pd.to_datetime(["2026-07-24", "2026-07-27"]),
        "is_open": [1, 1],
    }).to_parquet(calendar, index=False)

    assert scheduled_trade_dates(book, calendar, "2026-07-27") == ["2026-07-27"]


def test_candidate_schedule_retries_lagging_books_and_skips_pre_cutover_dates(tmp_path: Path) -> None:
    root = tmp_path / "paper"
    for name, last in (("prefix_one", "2026-07-24"), ("prefix_two", "2026-07-23")):
        book = root / name
        book.mkdir(parents=True)
        (book / "book_config.json").write_text(json.dumps({
            "first_eligible_trade_date": "2026-07-23",
        }), encoding="utf-8")
        (book / "state.json").write_text(json.dumps({"last_trade_date": last}), encoding="utf-8")
    calendar = tmp_path / "calendar.parquet"
    pd.DataFrame({
        "trade_date": pd.to_datetime(["2026-07-23", "2026-07-24", "2026-07-27"]),
        "is_open": [1, 1, 1],
    }).to_parquet(calendar, index=False)

    assert scheduled_candidate_dates(root, "prefix", calendar, "2026-07-27") == [
        "2026-07-24", "2026-07-27",
    ]


def test_local_market_status_distinguishes_open_closed_and_unknown(tmp_path: Path) -> None:
    calendar = tmp_path / "calendar.parquet"
    pd.DataFrame({
        "trade_date": pd.to_datetime(["2026-07-24", "2026-07-25"]),
        "is_open": [1, 0],
    }).to_parquet(calendar, index=False)
    assert local_market_status(calendar, "2026-07-24") == OPEN
    assert local_market_status(calendar, "2026-07-25") == CLOSED
    assert local_market_status(calendar, "2026-07-27") == UNKNOWN
