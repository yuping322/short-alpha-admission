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
