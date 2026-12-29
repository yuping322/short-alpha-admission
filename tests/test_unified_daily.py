from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path

import pandas as pd
import pytest

from short_alpha_admission.config import default_app_config
from short_alpha_admission.contracts.portfolio_release import _canonical_strategy_budget_sha256, build_portfolio_approval
from short_alpha_admission.workflows.daily import run_one_day
from short_alpha_admission.workflows.paper import (
    PYTHON_FORMAL_BOOK, predecessor_for_book, profile_for_book,
)
from short_alpha_admission_extensions.config import ConfigCatalog


PROJECT = Path(__file__).resolve().parents[1]


def test_new_paper_sessions_only_accept_the_unified_book(tmp_path: Path) -> None:
    app = default_app_config(tmp_path)
    assert profile_for_book(app, app.daily.portfolio_book) == "unified_portfolio_v1"
    assert predecessor_for_book(app, app.daily.portfolio_book) == PYTHON_FORMAL_BOOK
    with pytest.raises(ValueError, match="only support the unified portfolio"):
        profile_for_book(app, PYTHON_FORMAL_BOOK)


def _contracts(root: Path) -> tuple[Path, Path]:
    allocations = [{
        "strategy_id": "micro_cap_core_v2", "version": "v2",
        "allocation": 0.3, "selected": True,
    }]
    policy_sha = "b" * 64
    decision = _canonical_strategy_budget_sha256(
        policy_sha256=policy_sha,
        valid_from="2026-09-01",
        valid_until=None,
        allocations=allocations,
        cash_weight=0.7,
    )
    release = root / "portfolio_release.json"
    release.write_text(json.dumps({
        "schema_version": "portfolio_release/1.0",
        "portfolio_release_id": f"pr-{decision[:20]}",
        "decision_sha256": decision,
        "policy_sha256": policy_sha,
        "decision_level": "STRATEGY_BUDGET",
        "status": "OPTIMAL",
        "valid_from": "2026-09-01",
        "cash_weight": 0.7,
        "allocations": allocations,
        "audit": {
            "status": "PASS", "hard_constraint_violations": [],
            "total_allocation": 0.3,
        },
    }), encoding="utf-8")
    approval = root / "portfolio_approval.json"
    approval.write_text(json.dumps(build_portfolio_approval(
        release, approved_by="committee", approved_at="2026-09-08T18:00:00+08:00",
    )), encoding="utf-8")
    return release, approval


def test_daily_runs_one_unified_profile_and_book(tmp_path: Path, monkeypatch) -> None:
    state = tmp_path / "state"
    monkeypatch.setenv("SAA_STATE_ROOT", str(state))
    app = default_app_config(tmp_path)
    app = replace(app, daily=replace(app.daily, catch_up=False, generate_review=False))
    runtime = ConfigCatalog.run_config("unified_portfolio_v1", project_root=PROJECT)
    release, approval = _contracts(tmp_path)
    calls: dict[str, object] = {}

    monkeypatch.setattr(
        "short_alpha_admission.workflows.daily._runtime", lambda profile_id, _app: runtime,
    )
    monkeypatch.setattr(
        "short_alpha_admission.workflows.daily.policy", lambda _policy_id: {},
    )
    monkeypatch.setattr(
        "short_alpha_admission.workflows.daily.market_status", lambda *_args: "OPEN",
    )

    def refresh(*, date, profile_ids, app):
        calls["refresh_profiles"] = profile_ids
        return {"status": "COMPLETE", "trade_date": date}

    def regime(**kwargs):
        output = kwargs["output"]
        output.mkdir(parents=True)
        (output / "manifest.json").write_text(
            json.dumps({"status": "PASS"}), encoding="utf-8",
        )

    def ensure(**kwargs):
        calls["book_id"] = kwargs["book_id"]
        calls["book_profile"] = kwargs["profile_id"]
        calls["book_release"] = kwargs["portfolio_release_path"]
        book = state / "short_alpha_review" / "paper" / kwargs["book_id"]
        book.mkdir(parents=True)
        return book, {}

    def session(**kwargs):
        calls["session_release"] = kwargs["portfolio_release_path"]
        target = tmp_path / "session"
        target.mkdir()
        (target / "manifest.json").write_text(
            json.dumps({"status": "COMPLETE"}), encoding="utf-8",
        )
        pd.DataFrame(columns=[
            "requested_notional", "filled_notional", "reject_reason",
        ]).to_parquet(target / "fills.parquet", index=False)
        return target

    monkeypatch.setattr("short_alpha_admission.workflows.daily.run_refresh", refresh)
    monkeypatch.setattr("short_alpha_admission.workflows.daily.run_regime_check", regime)
    monkeypatch.setattr("short_alpha_admission.workflows.daily.ensure_python_book", ensure)
    monkeypatch.setattr("short_alpha_admission.workflows.daily.run_due_session", session)

    manifest = run_one_day(
        app, "2026-09-08", {"schema_version": "config_sources/1.0"},
        portfolio_release_path=release, portfolio_approval_path=approval,
    )
    payload = json.loads(manifest.read_text(encoding="utf-8"))

    assert payload["schema_version"] == "daily_run/1.0"
    assert payload["status"] == "COMPLETE"
    assert set(payload["runtime_configs"]) == {"unified_portfolio_v1"}
    assert payload["runtime_configs"]["unified_portfolio_v1"]["config_schema_version"] == (
        "runtime_config/2.0"
    )
    assert payload["runtime_configs"]["unified_portfolio_v1"]["resolved_config"]
    assert [row["stage"] for row in payload["stages"]] == [
        "portfolio_contract", "data_refresh", "regime", "portfolio_paper",
    ]
    assert calls == {
        "refresh_profiles": ["unified_portfolio_v1"],
        "book_id": "unified_portfolio_v1",
        "book_profile": "unified_portfolio_v1",
        "book_release": release.resolve(),
        "session_release": release.resolve(),
    }


def test_daily_blocks_before_refresh_when_approval_is_not_bound(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("SAA_STATE_ROOT", str(tmp_path / "state"))
    app = default_app_config(tmp_path)
    runtime = ConfigCatalog.run_config("unified_portfolio_v1", project_root=PROJECT)
    release, approval = _contracts(tmp_path)
    approval.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        "short_alpha_admission.workflows.daily._runtime", lambda profile_id, _app: runtime,
    )
    monkeypatch.setattr(
        "short_alpha_admission.workflows.daily.policy", lambda _policy_id: {},
    )
    monkeypatch.setattr(
        "short_alpha_admission.workflows.daily.market_status", lambda *_args: "OPEN",
    )
    monkeypatch.setattr(
        "short_alpha_admission.workflows.daily.run_refresh",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("refresh must not run")),
    )

    manifest = run_one_day(
        app, "2026-09-08", {}, portfolio_release_path=release,
        portfolio_approval_path=approval,
    )
    payload = json.loads(manifest.read_text(encoding="utf-8"))

    assert payload["status"] == "BLOCKED"
    assert payload["errors"][0]["stage"] == "portfolio_contract"


def test_daily_blocks_when_market_status_is_unknown(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SAA_STATE_ROOT", str(tmp_path / "state"))
    app = default_app_config(tmp_path)
    runtime = ConfigCatalog.run_config("unified_portfolio_v1", project_root=PROJECT)
    release, approval = _contracts(tmp_path)
    monkeypatch.setattr("short_alpha_admission.workflows.daily._runtime", lambda profile_id, _app: runtime)
    monkeypatch.setattr("short_alpha_admission.workflows.daily.policy", lambda _policy_id: {})
    monkeypatch.setattr(
        "short_alpha_admission.workflows.daily.run_refresh",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("refresh must not run on UNKNOWN")),
    )
    manifest = run_one_day(
        app, "2026-09-08", {}, portfolio_release_path=release, portfolio_approval_path=approval,
    )
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    assert payload["status"] == "BLOCKED"
    assert payload["errors"][0]["stage"] == "market_status"


@pytest.mark.parametrize("message,as_block", [
    ("您的token不对，请确认。", False),
    ("TUSHARE_TOKEN is required for daily data refresh", False),
    ("您的token不对，请确认。", True),
])
def test_daily_stops_retry_on_credential_error(tmp_path: Path, monkeypatch, message: str, as_block: bool) -> None:
    monkeypatch.setenv("SAA_STATE_ROOT", str(tmp_path / "state"))
    app = default_app_config(tmp_path)
    app = replace(app, retry=replace(app.retry, delay_seconds=0))
    runtime = ConfigCatalog.run_config("unified_portfolio_v1", project_root=PROJECT)
    release, approval = _contracts(tmp_path)
    monkeypatch.setattr("short_alpha_admission.workflows.daily._runtime", lambda *_: runtime)
    monkeypatch.setattr("short_alpha_admission.workflows.daily.policy", lambda *_: {})
    monkeypatch.setattr("short_alpha_admission.workflows.daily.market_status", lambda *_: "OPEN")
    calls = []

    def refresh(*args):
        calls.append(args)
        if as_block:
            return {"status": "DATA_BLOCKED", "blocked_datasets": [{"reason": message + " private-value"}]}
        raise RuntimeError(message + " private-value")

    monkeypatch.setattr("short_alpha_admission_extensions.commands.data_refresh.run_runtime_refresh", refresh)
    manifest = run_one_day(
        app, "2026-09-08", {}, portfolio_release_path=release, portfolio_approval_path=approval,
    )
    payload = json.loads(manifest.read_text())
    assert payload["status"] == "BLOCKED"
    assert len(calls) == 1
    assert payload["errors"][0]["stage"] == "data_refresh"
    assert "SOURCE_AUTH_FAILED" in payload["errors"][0]["error"]
    assert "private-value" not in manifest.read_text()


def test_transient_data_source_errors_still_retry(tmp_path: Path, monkeypatch) -> None:
    from short_alpha_admission.workflows.daily import retry
    from short_alpha_admission_extensions.data_sources import plugin

    app = default_app_config(tmp_path)
    app = replace(app, retry=replace(app.retry, delay_seconds=0))
    calls = []

    def refresh(*args):
        calls.append(args)
        if len(calls) == 1:
            raise ConnectionError("temporary failure")
        return {"status": "PASS"}

    monkeypatch.setattr("short_alpha_admission_extensions.commands.data_refresh.run_runtime_refresh", refresh)
    result = retry(lambda: plugin.refresh_runtime(
        project_root=tmp_path, data_root=tmp_path, profile=None, trade_date="2026-09-08", settings=app.refresh,
    ), app)
    assert result == {"status": "PASS"}
    assert len(calls) == 2


def _write_open_calendar(data_root: Path, dates: list[str]) -> None:
    cal_dir = data_root / "tushare" / "trade_cal"
    cal_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({
        "trade_date": dates,
        "is_open": [1] * len(dates),
    }).to_parquet(cal_dir / "all.parquet", index=False)


def _setup_fake_daily_env(tmp_path: Path, monkeypatch, dates: list[str]):
    from short_alpha_admission.refresh import DailyRefresh

    state = tmp_path / "state"
    data_root = tmp_path / "data"
    monkeypatch.setenv("SAA_STATE_ROOT", str(state))
    monkeypatch.setenv("SAA_DATA_ROOT", str(data_root))
    _write_open_calendar(data_root, dates)
    app = default_app_config(tmp_path)
    app = replace(
        app,
        daily=replace(app.daily, catch_up=True, generate_review=False),
        retry=replace(app.retry, max_attempts=3, delay_seconds=0),
    )
    runtime = ConfigCatalog.run_config("unified_portfolio_v1", project_root=PROJECT)
    release, approval = _contracts(tmp_path)
    monkeypatch.setattr("short_alpha_admission.workflows.daily._runtime", lambda *_: runtime)
    monkeypatch.setattr("short_alpha_admission.workflows.daily.policy", lambda *_: {})

    session_writes: list[str] = []

    def regime(**kwargs):
        output = kwargs["output"]
        output.mkdir(parents=True, exist_ok=True)
        (output / "manifest.json").write_text(json.dumps({"status": "PASS"}), encoding="utf-8")

    def ensure(**kwargs):
        book = state / "short_alpha_review" / "paper" / kwargs["book_id"]
        book.mkdir(parents=True, exist_ok=True)
        return book, {}

    def session(**kwargs):
        td = kwargs["trade_date"]
        session_writes.append(td)
        target = state / "short_alpha_review" / "paper" / kwargs["book_id"] / "sessions" / f"trade_date={td}"
        target.mkdir(parents=True, exist_ok=True)
        (target / "manifest.json").write_text(json.dumps({"status": "COMPLETE"}), encoding="utf-8")
        pd.DataFrame(columns=[
            "requested_notional", "filled_notional", "reject_reason",
        ]).to_parquet(target / "fills.parquet", index=False)
        return target

    monkeypatch.setattr("short_alpha_admission.workflows.daily.run_regime_check", regime)
    monkeypatch.setattr("short_alpha_admission.workflows.daily.ensure_python_book", ensure)
    monkeypatch.setattr("short_alpha_admission.workflows.daily.run_due_session", session)
    monkeypatch.setattr("short_alpha_admission.workflows.daily.session_artifact_issues", lambda *a, **k: [])

    class _FakeCatalog:
        def normalize(self, dataset_id: str, frame: pd.DataFrame) -> pd.DataFrame:
            return frame

        def validate(self, dataset_id: str, frame: pd.DataFrame, trade_date: str):
            class _Check:
                status = "PASS"
                reason = "ok"
                row_count = len(frame)
                symbol_count = 1
            return _Check()

        def publish_dataset(self, d_root: Path, dataset_id: str, incoming: pd.DataFrame, **kwargs):
            return []

    def _run_with_source(source):
        def _runtime_refresh(project, d_root, profile, trade_date, settings):
            refresher = DailyRefresh(
                d_root.parent, source,
                output_root=state / "short_alpha_review" / "daily_refresh_runs",
                catalog=_FakeCatalog(),
                data_root=d_root,
            )
            res = refresher.run(trade_date, datasets=("stock_daily", "daily_basic"), publish=True)
            if res.status != "DATA_READY":
                blocked = [
                    {
                        "dataset_id": str(row.dataset_id),
                        "status": str(row.status),
                        "reason": str(row.reason),
                    }
                    for row in res.source_status.itertuples(index=False)
                    if str(row.status) != "PASS"
                ]
                return {"status": "DATA_BLOCKED", "failed_date": trade_date, "blocked_datasets": blocked}
            return {"status": "DATA_READY", "dates": [trade_date]}

        monkeypatch.setattr(
            "short_alpha_admission_extensions.commands.data_refresh.run_runtime_refresh",
            _runtime_refresh,
        )

    return app, state, data_root, release, approval, session_writes, _run_with_source


def test_daily_fake_source_permanent_auth_failure_stops_retry_and_catchup(
    tmp_path: Path, monkeypatch,
) -> None:
    from short_alpha_admission.workflows.daily import daily_exit_code, run_daily

    app, state, data_root, release, approval, session_writes, wire_source = _setup_fake_daily_env(
        tmp_path, monkeypatch, ["2026-09-07", "2026-09-08", "2026-09-09"],
    )
    # Seed 2026-09-07 as the last completed day so catch-up starts at 2026-09-08.
    seed_dir = state / "short_alpha_review" / "daily" / "trade_date=2026-09-07"
    seed_dir.mkdir(parents=True, exist_ok=True)
    (seed_dir / "manifest.json").write_text(
        json.dumps({"status": "COMPLETE", "trade_date": "2026-09-07"}), encoding="utf-8",
    )

    fetch_calls: list[tuple[str, str]] = []

    class _RejectAuthSource:
        source_id = "fake_tushare"

        def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
            fetch_calls.append((dataset_id, trade_date))
            raise RuntimeError("您的token不对，请确认。 secret-token-leak-999")

    wire_source(_RejectAuthSource())

    # Trigger 1: permanent auth failure must stop after 1st dataset & 1st attempt (no in-run retry).
    manifest = run_daily(
        app, "2026-09-09", {}, portfolio_release_path=release, portfolio_approval_path=approval,
    )
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    alert_path = state / "short_alpha_review" / "alerts" / "daily_20260908.json"
    alert = json.loads(alert_path.read_text(encoding="utf-8"))
    refresh_manifest_text = (
        state / "short_alpha_review" / "daily_refresh_runs" / "trade_date=2026-09-08" / "manifest.json"
    ).read_text(encoding="utf-8")

    assert payload["trade_date"] == "2026-09-08"
    assert payload["status"] == "BLOCKED"
    assert daily_exit_code(manifest) == 2
    assert len(fetch_calls) == 1
    assert "SOURCE_AUTH_FAILED" in payload["errors"][0]["error"]
    assert alert["status"] == "OPEN"
    assert alert["daily_status"] == "BLOCKED"
    assert "SOURCE_AUTH_FAILED" in alert["errors"][0]["error"]
    assert "secret-token-leak-999" not in manifest.read_text(encoding="utf-8")
    assert "secret-token-leak-999" not in alert_path.read_text(encoding="utf-8")
    assert "secret-token-leak-999" not in refresh_manifest_text
    assert not (state / "short_alpha_review" / "daily" / "trade_date=2026-09-09" / "manifest.json").exists()
    assert session_writes == []
    assert not (data_root / "source_publish_times.json").exists()

    # Trigger 2 (next scheduled trigger): BLOCKED is not cached, so it re-attempts 2026-09-08 once.
    manifest2 = run_daily(
        app, "2026-09-09", {}, portfolio_release_path=release, portfolio_approval_path=approval,
    )
    assert daily_exit_code(manifest2) == 2
    assert len(fetch_calls) == 2
    assert session_writes == []
    assert not (state / "short_alpha_review" / "daily" / "trade_date=2026-09-09" / "manifest.json").exists()


def test_daily_fake_source_transient_outage_recovery_and_idempotent_replay(
    tmp_path: Path, monkeypatch,
) -> None:
    from short_alpha_admission.workflows.daily import daily_exit_code, run_daily

    app, state, data_root, release, approval, session_writes, wire_source = _setup_fake_daily_env(
        tmp_path, monkeypatch, ["2026-09-07", "2026-09-08", "2026-09-09"],
    )
    seed_dir = state / "short_alpha_review" / "daily" / "trade_date=2026-09-07"
    seed_dir.mkdir(parents=True, exist_ok=True)
    (seed_dir / "manifest.json").write_text(
        json.dumps({"status": "COMPLETE", "trade_date": "2026-09-07"}), encoding="utf-8",
    )

    state_box = {"mode": "down", "attempts": 0, "transient_left": 1}

    class _FlakySource:
        source_id = "fake_tushare"

        def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
            state_box["attempts"] += 1
            if state_box["mode"] == "down":
                raise ConnectionError("network unreachable")
            if state_box["mode"] == "recover" and trade_date == "2026-09-08" and dataset_id == "stock_daily":
                if state_box["transient_left"] > 0:
                    state_box["transient_left"] -= 1
                    raise ConnectionError("transient blip")
            return pd.DataFrame({"trade_date": [trade_date], "stock_code": ["000001.SZ"], "close": [10.0]})

    wire_source(_FlakySource())

    # Phase 1: full outage exhausts max_attempts=3, blocks 2026-09-08, does not skip to 2026-09-09.
    m_down = run_daily(
        app, "2026-09-09", {}, portfolio_release_path=release, portfolio_approval_path=approval,
    )
    assert daily_exit_code(m_down) == 2
    assert json.loads(m_down.read_text(encoding="utf-8"))["status"] == "BLOCKED"
    assert state_box["attempts"] == 6  # 3 attempts x 2 datasets
    assert json.loads((state / "short_alpha_review" / "alerts" / "daily_20260908.json").read_text())["status"] == "OPEN"
    assert session_writes == []
    assert not (state / "short_alpha_review" / "daily" / "trade_date=2026-09-09" / "manifest.json").exists()

    # Phase 2: network recovers (with 1 transient glitch retried in-run), catches up 09-08 then 09-09.
    state_box["mode"] = "recover"
    m_ok = run_daily(
        app, "2026-09-09", {}, portfolio_release_path=release, portfolio_approval_path=approval,
    )
    assert daily_exit_code(m_ok) == 0
    assert json.loads(m_ok.read_text(encoding="utf-8"))["trade_date"] == "2026-09-09"
    assert json.loads(m_ok.read_text(encoding="utf-8"))["status"] == "COMPLETE"
    assert json.loads((state / "short_alpha_review" / "alerts" / "daily_20260908.json").read_text())["status"] == "RECOVERED"
    assert session_writes == ["2026-09-08", "2026-09-09"]

    # Phase 3: idempotent replay performs zero fetches and zero duplicate ledger writes.
    attempts_before = state_box["attempts"]
    m_replay = run_daily(
        app, "2026-09-09", {}, portfolio_release_path=release, portfolio_approval_path=approval,
    )
    assert daily_exit_code(m_replay) == 0
    assert state_box["attempts"] == attempts_before
    assert session_writes == ["2026-09-08", "2026-09-09"]


def test_token_resolution_precedence(tmp_path: Path, monkeypatch) -> None:
    from short_alpha_admission_extensions.commands.data_refresh import _token

    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    monkeypatch.delenv("ANALYSIS_TUSHARE_TOKEN", raising=False)
    assert _token(tmp_path) == ""

    (tmp_path / ".env").write_text("ANALYSIS_TUSHARE_TOKEN=dummy-dotenv-alt\n", encoding="utf-8")
    assert _token(tmp_path) == "dummy-dotenv-alt"

    (tmp_path / ".env").write_text(
        "ANALYSIS_TUSHARE_TOKEN=dummy-dotenv-alt\nTUSHARE_TOKEN=dummy-dotenv-primary\n",
        encoding="utf-8",
    )
    assert _token(tmp_path) == "dummy-dotenv-primary"

    monkeypatch.setenv("ANALYSIS_TUSHARE_TOKEN", "dummy-env-alt")
    assert _token(tmp_path) == "dummy-env-alt"

    monkeypatch.setenv("TUSHARE_TOKEN", "dummy-env-primary")
    assert _token(tmp_path) == "dummy-env-primary"
