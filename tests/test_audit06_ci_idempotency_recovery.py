"""Regression tests for Audit 06 (CI dual-track, idempotency, atomic writes & crash recovery)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import pandas as pd
import pytest

import short_alpha_admission.data.release as data_release
from scripts import run_daily_paper_ci as ci_runner
from short_alpha_admission.artifacts.store import artifact_hashes, prepare_run, write_json
from short_alpha_admission.infrastructure.files import atomic_write_parquet
from short_alpha_admission.paper.evidence import session_artifact_issues
from short_alpha_admission.refresh.orchestrator import DailyRefresh
from short_alpha_admission.refresh.publish import commit_staged_publications

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_a06_01_shadow_pnl_does_not_contaminate_sealed_session_manifest(tmp_path: Path) -> None:
    """A06-01: Computing shadow PnL after session seal must not pollute session_dir."""
    data_root = tmp_path / "data"
    (data_root / "stocks").mkdir(parents=True)
    (data_root / "tushare" / "trade_cal").mkdir(parents=True)
    days = pd.to_datetime(["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"])
    pd.DataFrame({
        "trade_date": days.strftime("%Y-%m-%d"),
        "exchange": "SSE",
        "is_open": 1,
    }).to_parquet(data_root / "tushare" / "trade_cal" / "all.parquet", index=False)
    pd.DataFrame([
        {
            "stock_code": "sh.600000",
            "trade_date": d,
            "open": 10.0 + i * 0.2,
            "high": 10.5 + i * 0.2,
            "low": 9.8 + i * 0.2,
            "close": 10.2 + i * 0.2,
            "pre_close": 10.0 + max(0, i - 1) * 0.2,
            "volume": 1_000_000.0,
            "amount": 50_000_000.0,
        }
        for i, d in enumerate(days)
    ]).to_parquet(data_root / "stocks" / "stock_daily_full.parquet", index=False)

    book_dir = tmp_path / "paper" / "test_book"
    session_dir = book_dir / "sessions" / "trade_date=2026-12-04"
    session_dir.mkdir(parents=True)
    pd.DataFrame([
        {
            "strategy_id": "shadow_alpha_v1",
            "run_state": "SHADOW",
            "status": "OBSERVATION_ONLY",
            "current_signal_count": 1,
            "planned_order_count": 0,
            "reason": "zero_allocation_observation",
            "execution_status": "SUCCEEDED",
        }
    ]).to_csv(session_dir / "strategy_status.csv", index=False)
    pd.DataFrame([
        {
            "strategy_id": "shadow_alpha_v1",
            "stock_code": "sh.600000",
            "trade_date": pd.Timestamp("2026-12-01"),
            "signal_date": pd.Timestamp("2026-12-01"),
            "side": "long",
            "target_weight": 1.0,
            "hold_days": 2,
            "score": 1.0,
            "signal_strength": 1.0,
        }
    ]).to_parquet(session_dir / "research_signals.parquet", index=False)

    manifest = {
        "schema_version": "paper_session/1.0",
        "status": "COMPLETE",
        "book_kind": "REHEARSAL",
        "trade_date": "2026-12-04",
        "artifacts": artifact_hashes(session_dir),
    }
    write_json(session_dir / "manifest.json", manifest)

    shadow_out = ci_runner._compute_stock_shadow_pnl(
        session_dir, data_root, "2026-12-04", project_root_dir=tmp_path,
    )
    assert "shadow_alpha_v1" in shadow_out
    assert not (session_dir / "shadow_daily_pnl.parquet").exists()
    assert (book_dir / "shadow" / "shadow_daily_pnl_2026-12-04.parquet").is_file()
    assert not [i for i in session_artifact_issues(session_dir, manifest, require_forward_context=False) if i.get("reason") == "unhashed_session_artifacts"]


@pytest.mark.parametrize(("book_id", "netted"), [
    (ci_runner.STABLE_BOOK, False),
    ("live_low_turnover_50w_v0139", True),
])
def test_a06_02_missed_session_recovery_runs_after_refresh_without_same_day_release_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, book_id: str, netted: bool,
) -> None:
    """A06-02: Missed-session catch-up must run after calendar/data refresh and not require same-day release."""
    data_root = tmp_path / "data"
    state_root = tmp_path / "var"
    cal_dir = data_root / "tushare" / "trade_cal"
    cal_dir.mkdir(parents=True)
    pd.DataFrame([
        {"trade_date": "2026-12-01", "is_open": 1},
        {"trade_date": "2026-12-02", "is_open": 1},
        {"trade_date": "2026-12-03", "is_open": 1},
    ]).to_parquet(cal_dir / "all.parquet", index=False)

    monkeypatch.setenv("SAA_ALLOW_STABLE_REHEARSAL_BOOK", "1")
    book_dir = state_root / "short_alpha_review" / "paper" / book_id
    prev_session = book_dir / "sessions" / "trade_date=2026-12-01"
    prev_session.mkdir(parents=True)
    write_json(prev_session / "manifest.json", {
        "status": "COMPLETE",
        "trade_date": "2026-12-01",
        "book_kind": "REHEARSAL",
        "history_start": "2026-01-01",
        **({"account_execution": "netted_shares_v1"} if netted else {}),
    })

    monkeypatch.setenv("SAA_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("SAA_DATA_ROOT", str(data_root))
    monkeypatch.setenv("SAA_STATE_ROOT", str(state_root))
    monkeypatch.setenv("TUSHARE_TOKEN", "dummy-token")

    call_log: list[tuple] = []

    class _Alloc:
        def __init__(self, sid: str, alloc: float) -> None:
            self.strategy_id = sid
            self.allocation = alloc
            self.enabled = True

    class _Runtime:
        start = "2026-01-01"
        allocations = [_Alloc("s1", 1.0)]

    monkeypatch.setattr(ci_runner, "run_config", lambda *_a, **_kw: _Runtime())
    monkeypatch.setattr(ci_runner, "resolve_runtime_paths", lambda rt, _app: rt)
    monkeypatch.setattr(ci_runner, "policy", lambda *_a, **_kw: "default")
    monkeypatch.setattr(ci_runner, "execution_contract", lambda *_a, **_kw: {
        "one_way_cost": 0.001,
        "paper_slippage_bps": 10.0,
        "capital_base_cny": 500_000.0,
        "min_amount_cny": 20_000_000.0,
        "max_open_gap": 0.05,
        "participation_rate": 0.1,
    })
    monkeypatch.setattr(
        ci_runner, "ensure_trade_calendar_bootstrapped",
        lambda *_a, **_kw: call_log.append(("calendar_bootstrap",)) or (cal_dir / "all.parquet"),
    )
    monkeypatch.setattr(
        ci_runner, "ensure_index_weights_bootstrapped",
        lambda *_a, **_kw: call_log.append(("index_weights_bootstrap",)),
    )
    monkeypatch.setattr(
        ci_runner, "run_refresh",
        lambda **kw: call_log.append(("run_refresh", kw.get("date"))) or {"status": "COMPLETE"},
    )
    monkeypatch.setattr(ci_runner, "config_sha256", lambda *_a, **_kw: "fake-sha")
    monkeypatch.setattr(
        ci_runner, "release_manifest",
        lambda *_a, **_kw: (tmp_path, {"status": "DATA_READY"}),
    )

    def _fake_run_paper_daily(**kw):
        assert kw["account_execution"] is netted
        td = kw["trade_date"]
        req_rel = kw.get("require_data_release", False)
        call_log.append(("run_paper_daily", td, req_rel))
        sdir = book_dir / "sessions" / f"trade_date={td}"
        sdir.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(columns=["stock_code", "feasible_weight"]).to_parquet(
            sdir / "portfolio_targets.parquet", index=False,
        )
        pd.DataFrame(columns=["stock_code", "order_notional"]).to_parquet(
            sdir / "netted_orders.parquet", index=False,
        )
        write_json(sdir / "manifest.json", {
            "status": "COMPLETE",
            "trade_date": td,
            "book_kind": "REHEARSAL",
            "runtime_config_id": "live_low_turnover_50w_v1",
            "artifact_hashes": artifact_hashes(sdir),
        })
        return sdir

    monkeypatch.setattr(ci_runner, "run_paper_daily", _fake_run_paper_daily)
    monkeypatch.setattr(ci_runner, "_compute_stock_shadow_pnl", lambda *_a, **_kw: {})
    monkeypatch.setattr(ci_runner, "render_daily_report_markdown", lambda **_kw: "# ok\n")

    rc = ci_runner.main([
        "--profile", "live_low_turnover_50w_v1",
        "--book", book_id,
        "--date", "2026-12-03",
        "--skip-etf",
    ])
    assert rc == 0

    today_refresh_idx = next(
        i for i, item in enumerate(call_log)
        if item[0] == "run_refresh" and item[1] == "2026-12-03"
    )
    gap_refresh_idx = next(
        i for i, item in enumerate(call_log)
        if item[0] == "run_refresh" and item[1] == "2026-12-02"
    )
    catchup_idx = next(
        i for i, item in enumerate(call_log)
        if item[0] == "run_paper_daily" and item[1] == "2026-12-02"
    )
    today_idx = next(
        i for i, item in enumerate(call_log)
        if item[0] == "run_paper_daily" and item[1] == "2026-12-03"
    )
    assert today_refresh_idx < gap_refresh_idx < catchup_idx < today_idx
    assert call_log[catchup_idx][2] is False


def test_a06_02b_settle_date_clamps_before_after_close_cutoff(tmp_path: Path) -> None:
    """Implicit today must clamp to the prior exchange-open day before 20:00 Asia/Shanghai."""
    cal_dir = tmp_path / "tushare" / "trade_cal"
    cal_dir.mkdir(parents=True)
    pd.DataFrame([
        {"trade_date": "2026-12-12", "is_open": 1},
        {"trade_date": "2026-12-13", "is_open": 0},
        {"trade_date": "2026-12-14", "is_open": 0},
        {"trade_date": "2026-12-15", "is_open": 1},
    ]).to_parquet(cal_dir / "all.parquet", index=False)
    calendar_path = cal_dir / "all.parquet"

    early = datetime(2026, 12, 15, 18, 11, tzinfo=ci_runner.SHANGHAI_TZ)
    clamped, note = ci_runner.resolve_settle_trade_date(
        "2026-12-15", calendar_path=calendar_path, now=early, date_explicit=False,
    )
    assert clamped == "2026-12-12"
    assert note and "clamping settle date" in note

    late = datetime(2026, 12, 15, 20, 23, tzinfo=ci_runner.SHANGHAI_TZ)
    kept, note_late = ci_runner.resolve_settle_trade_date(
        "2026-12-15", calendar_path=calendar_path, now=late, date_explicit=False,
    )
    assert kept == "2026-12-15"
    assert note_late is None

    explicit, note_explicit = ci_runner.resolve_settle_trade_date(
        "2026-12-15", calendar_path=calendar_path, now=early, date_explicit=True,
    )
    assert explicit == "2026-12-15"
    assert note_explicit is None


def test_a06_03_v0139_workflow_uses_real_ledger_files_not_book_json() -> None:
    """A06-03: Workflow must check real state.json/book_config.json and not nonexistent book.json/account.json."""
    wf = (PROJECT_ROOT / ".github" / "workflows" / "daily_paper_v0139.yml").read_text(encoding="utf-8")
    assert "book.json" not in wf
    assert "account.json" not in wf
    assert "sessions/trade_date=*/shadow_daily_pnl.parquet" not in wf
    helper = (PROJECT_ROOT / ".github/scripts/paper_ledger.sh").read_text(encoding="utf-8")
    assert "paper_ledger.sh" in wf and "state.json" in helper
    assert "var/short_alpha_review/paper/*/state.json" in wf
    assert "Provisional after-close settle date" in wf
    assert "Refine settle date with SSE trade calendar" in wf
    assert "steps.settle.outputs.date" in wf
    assert "resolve_paper_settle_date.py" in wf
    assert "cron: '11 14 * * 1-5'" in wf
    assert "paper-state-v0139" in wf
    # Temporary: run recovery fixes from main until v0.1.39.1 is cut.
    assert "default: 'main'" in wf

    wf38 = (PROJECT_ROOT / ".github" / "workflows" / "daily_paper.yml").read_text(encoding="utf-8")
    assert "Provisional after-close settle date" in wf38
    assert "Refine settle date with SSE trade calendar" in wf38
    assert "steps.settle.outputs.date" in wf38
    assert "resolve_paper_settle_date.py" in wf38
    assert "cron: '5 14 * * 1-5'" in wf38
    assert "SAA_ALLOW_STABLE_REHEARSAL_BOOK" in wf38
    assert "paper-state-v0138" in wf38
    # Schedule must track main tip so settle/gap fixes stay active without waiting for a new tag.
    assert "github.sha" in wf38


def test_a06_03b_workflow_settle_resolver_clamps_holidays_and_before_close(tmp_path: Path) -> None:
    """Workflow settle helper must honor SSE holidays and the 20:00 after-close cutoff."""
    from importlib.machinery import SourceFileLoader

    resolver = SourceFileLoader(
        "resolve_paper_settle_date",
        str(PROJECT_ROOT / ".github" / "scripts" / "resolve_paper_settle_date.py"),
    ).load_module()

    cal_dir = tmp_path / "tushare" / "trade_cal"
    cal_dir.mkdir(parents=True)
    pd.DataFrame([
        {"trade_date": "2026-12-12", "is_open": 1},
        {"trade_date": "2026-12-13", "is_open": 0},
        {"trade_date": "2026-12-14", "is_open": 0},
        {"trade_date": "2026-12-15", "is_open": 1},
        {"trade_date": "2026-12-16", "is_open": 0},
    ]).to_parquet(cal_dir / "all.parquet", index=False)
    calendar_path = cal_dir / "all.parquet"

    early = datetime(2026, 12, 15, 18, 11, tzinfo=resolver.SHANGHAI)
    date, note = resolver.resolve("2026-12-15", calendar_path=calendar_path, now=early, explicit=False)
    assert date == "2026-12-12"
    assert "before_close_clamp" in note

    late = datetime(2026, 12, 15, 20, 23, tzinfo=resolver.SHANGHAI)
    date, note = resolver.resolve("2026-12-15", calendar_path=calendar_path, now=late, explicit=False)
    assert date == "2026-12-15"
    assert note == "after_close"

    holiday_night = datetime(2026, 12, 16, 21, 0, tzinfo=resolver.SHANGHAI)
    date, note = resolver.resolve("2026-12-16", calendar_path=calendar_path, now=holiday_night, explicit=False)
    assert date == "2026-12-15"
    assert "after_close_holiday_clamp" in note

    # Year rollover: no row for the requested date must reach the remote calendar lookup.
    new_year = datetime(2027, 1, 4, 21, 0, tzinfo=resolver.SHANGHAI)
    assert resolver.resolve("2027-01-04", calendar_path=calendar_path, now=new_year) == ("2027-01-04", "after_close")

    kept, note = resolver.resolve("2026-12-16", calendar_path=calendar_path, now=early, explicit=True)
    assert kept == "2026-12-16"
    assert note == "explicit"


def test_a06_03c_etf_warn_does_not_fail_complete_paper_session() -> None:
    """COMPLETE paper sessions must exit 0 even when ETF defense reports WARN."""
    source = (PROJECT_ROOT / "scripts" / "run_daily_paper_ci.py").read_text(encoding="utf-8")
    assert 'return 3 if etf_status.startswith("WARN") else 0' not in source
    assert 'etf_status.startswith(("WARN", "DEGRADED"))' in source
    assert "paper session COMPLETE — exiting 0" in source
    assert 'SAA_ALLOW_STABLE_REHEARSAL_BOOK' in source


def test_a06_05_stale_staging_does_not_deadlock_release_or_prepare_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A06-05: Leftover .staging directories from a crashed attempt must not permanently deadlock retries."""
    # Part 1: publish_existing_release with leftover .staging dir
    profile = tmp_path / "forward.yaml"
    profile.write_text("schema_version: admission_config/1.1\n", encoding="utf-8")
    release_root = tmp_path / "releases"
    _, identity_sha256, _ = data_release._resolved_config(tmp_path, profile)
    stale_release_staging = release_root / ".staging" / "trade_date=2026-07-17" / f"profile={identity_sha256}"
    stale_release_staging.mkdir(parents=True)
    (stale_release_staging / "partial.tmp").write_text("crashed", encoding="utf-8")

    health = pd.DataFrame([{
        "strategy_id": "__daily_release__", "dataset_id": "stock_daily",
        "logical_name": "stock_daily", "trade_date": "2026-07-17",
        "status": "PASS", "reason": "current_trade_date_present", "row_count": 1,
    }])
    monkeypatch.setattr(data_release, "data_release_root", lambda _: release_root)
    monkeypatch.setattr(data_release, "verify_release", lambda *_: (health, {"provider_id": "fake"}))

    published = data_release.publish_existing_release(tmp_path, tmp_path, profile, "2026-07-17")
    assert (published / "manifest.json").is_file()

    # Part 2: prepare_run with leftover .staging/<run_id> dir
    runs_root = tmp_path / "runs"
    (runs_root / ".staging" / "run-crash-1").mkdir(parents=True)
    staging, final = prepare_run(runs_root, "run-crash-1")
    assert staging.is_dir()
    assert final == runs_root.resolve() / "run-crash-1"

    # Existing final directory must still raise FileExistsError
    final.mkdir(parents=True)
    with pytest.raises(FileExistsError):
        prepare_run(runs_root, "run-crash-1")


def test_a06_06_concurrent_atomic_writers_do_not_collide_and_call_fsync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A06-06: Atomic writers must use unique temp names (thread-safe) and invoke os.fsync."""
    target_store = tmp_path / "store.json"
    target_orch = tmp_path / "orch.json"

    def _worker(i: int) -> None:
        for j in range(15):
            write_json(target_store, {"worker": i, "iter": j})
            DailyRefresh._write_json_atomic(target_orch, {"worker": i, "iter": j})

    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(_worker, i) for i in range(8)]
        for f in futs:
            f.result()

    assert isinstance(json.loads(target_store.read_text(encoding="utf-8")), dict)
    assert isinstance(json.loads(target_orch.read_text(encoding="utf-8")), dict)

    fsync_calls: list[int] = []
    real_fsync = os.fsync

    def _spy_fsync(fd: int) -> None:
        fsync_calls.append(fd)
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", _spy_fsync)
    write_json(tmp_path / "sync_store.json", {"ok": True})
    DailyRefresh._write_json_atomic(tmp_path / "sync_orch.json", {"ok": True})
    atomic_write_parquet(pd.DataFrame([{"x": 1}]), tmp_path / "sync_table.parquet")
    assert len(fsync_calls) >= 3


def test_a06_07_commit_staged_publications_rolls_back_on_mid_batch_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A06-07: Mid-batch failure in commit_staged_publications must roll back already replaced files."""
    data_root = tmp_path / "data"
    stage_root = tmp_path / "stage"
    (data_root / "sub").mkdir(parents=True)
    (stage_root / "sub").mkdir(parents=True)

    a_target = data_root / "sub" / "a.parquet"
    b_target = data_root / "sub" / "b.parquet"
    pd.DataFrame([{"v": 1}]).to_parquet(a_target, index=False)
    pd.DataFrame([{"v": 2}]).to_parquet(b_target, index=False)

    a_staged = stage_root / "sub" / "a.parquet"
    b_staged = stage_root / "sub" / "b.parquet"
    pd.DataFrame([{"v": 10}]).to_parquet(a_staged, index=False)
    pd.DataFrame([{"v": 20}]).to_parquet(b_staged, index=False)

    real_replace = os.replace

    def _flaky_replace(src, dst):
        if Path(src) == b_staged and Path(dst) == b_target:
            raise OSError("simulated mid-commit disk error")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _flaky_replace)
    with pytest.raises(OSError, match="simulated mid-commit disk error"):
        commit_staged_publications(data_root, stage_root)

    # Both files must be restored to their pre-commit state (no torn batch)
    assert int(pd.read_parquet(a_target).iloc[0]["v"]) == 1
    assert int(pd.read_parquet(b_target).iloc[0]["v"]) == 2
    assert not list((data_root / "sub").glob("*.bak.*"))


def test_missing_or_invalid_calendar_never_records_holiday(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SAA_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("SAA_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("SAA_STATE_ROOT", str(tmp_path / "var"))
    args = ["--date", "2027-01-04", "--skip-refresh"]
    assert ci_runner.main(args) == 2
    cal = tmp_path / "data/tushare/trade_cal/all.parquet"
    cal.parent.mkdir(parents=True)
    pd.DataFrame({"trade_date": ["2027-01-04"], "is_open": [None]}).to_parquet(cal)
    with pytest.raises(RuntimeError, match="invalid or conflicting"):
        ci_runner.main(args)
    assert not list(tmp_path.rglob("*.done"))
    pd.DataFrame({"trade_date": ["2027-01-04"], "is_open": [0]}).to_parquet(cal)
    assert ci_runner.main(args) == 0
    assert len(list(tmp_path.rglob("2027-01-04.done"))) == 1


@pytest.mark.skipif(not all(shutil.which(tool) for tool in ("bash", "jq", "sha256sum", "tar")), reason="runner tools")
def test_paper_release_round_trip_and_skip_guard(tmp_path: Path) -> None:
    # Use the workflow's actual shell code, with only GitHub storage stubbed.
    helper = PROJECT_ROOT / ".github/scripts/paper_ledger.sh"
    gh = tmp_path / "gh"
    gh.write_text("""#!/usr/bin/env bash
set -eu
case "$2" in
  download) cp release.tar.gz "${!#}/$LEDGER_ASSET" ;;
  view) echo "${REMOTE_DAY:-}" ;;
  upload) cp "${4%#*}" release.tar.gz ;;
  *) exit 1 ;;
esac
""")
    gh.chmod(0o755)
    day = "2026-12-15"
    name = ci_runner.STABLE_BOOK
    env = dict(os.environ, BOOK=name, DEFAULT_BOOK=name, PROFILE=ci_runner.DEFAULT_PROFILE,
               RUNNER_TEMP=str(tmp_path), GITHUB_REPOSITORY="example/test",
               GITHUB_STEP_SUMMARY=str(tmp_path / "summary"), GITHUB_OUTPUT=str(tmp_path / "output"),
               LEDGER_TAG="test", LEDGER_ASSET="test.tar.gz", PATH=f"{tmp_path}:{os.environ['PATH']}")
    env.pop("BASH_ENV", None)
    env.pop("ENV", None)

    def run(command: str, *, check: bool = True) -> int:
        return subprocess.run(["bash", str(helper), command, day], env=env, cwd=tmp_path, check=check).returncode

    assert run("restore", check=False) != 0
    book = tmp_path / "var/short_alpha_review/paper" / name
    session = book / f"sessions/trade_date={day}"
    session.mkdir(parents=True)
    write_json(book / "state.json", {"last_trade_date": day})
    write_json(session / "manifest.json", {
        "trade_date": day, "status": "COMPLETE", "book_kind": "REHEARSAL",
        "run_id": name, "runtime_config_id": ci_runner.DEFAULT_PROFILE,
    })
    (session / "paper_report.html").write_text("report")
    (session / "portfolio_daily_pnl.parquet").write_bytes(b"test")
    run("restore")
    run("check")
    output = tmp_path / "output"
    assert output.read_text().endswith("skip=false\n")
    assert run("backup", check=False) != 0
    (tmp_path / "var/daily_reports").mkdir()
    (tmp_path / f"var/daily_reports/daily_report_{day}.md").write_text("daily")
    run("backup")
    env["REMOTE_DAY"] = day
    old = "2026-12-14"
    session.rename(book / f"sessions/trade_date={old}")
    previous = book / f"sessions/trade_date={old}/manifest.json"
    write_json(previous, {**json.loads(previous.read_text()), "trade_date": old})
    write_json(book / "state.json", {"last_trade_date": old})
    run("restore")
    assert json.loads((book / "state.json").read_text())["last_trade_date"] == day
    shutil.rmtree(book)
    run("restore")
    run("check")
    assert output.read_text().endswith("skip=true\n")
    (session / "paper_report.html").write_text("damaged")
    run("check")
    assert output.read_text().endswith("skip=false\n")
