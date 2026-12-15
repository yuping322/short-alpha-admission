from __future__ import annotations

from importlib.metadata import EntryPoint
import json
from pathlib import Path
import sys
import types

import pandas as pd
import pytest

from short_alpha_admission.config.app import default_app_config
from short_alpha_admission.plugins.configs import run_config
from short_alpha_admission.contracts.fpe_context import export_strategy_runtime_context
from short_alpha_admission.contracts.portfolio_release import (
    build_portfolio_approval,
    build_strategy_budget_release,
    load_portfolio_approval,
    load_portfolio_release,
)
from short_alpha_admission.paper.book import init_book, require_book
from short_alpha_admission.paper.main import run_paper_daily
from short_alpha_admission.plugins import commands as plugin_commands
from short_alpha_admission.plugins import coordination as plugin_coordination
from short_alpha_admission.plugins.discovery import (
    PluginCompatibilityError,
    plugin_metadata,
)
from short_alpha_admission.workflows.daily import portfolio_session_check
from short_alpha_admission_extensions.integrations import analysis_v2_bridge


def _write_release_and_approval(
    tmp_path: Path,
    *,
    valid_from: str = "2026-09-01",
    valid_until: str | None = "2026-09-30",
) -> tuple[Path, Path]:
    payload = build_strategy_budget_release(
        {"alpha": 0.6}, valid_from=valid_from, valid_until=valid_until,
    )
    rel_path = tmp_path / "portfolio_release.json"
    rel_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    approval = build_portfolio_approval(
        rel_path, approved_by="auditor", approved_at="2026-09-01T09:00:00+08:00",
    )
    app_path = tmp_path / "portfolio_approval.json"
    app_path.write_text(json.dumps(approval, indent=2), encoding="utf-8")
    return rel_path, app_path


# ---------------------------------------------------------------------------
# A01-01 (P0): Non-hex hash & canonical decision_sha256 tamper verification
# ---------------------------------------------------------------------------
def test_a01_01_rejects_non_hex_hashes_and_verifies_canonical_decision_sha(tmp_path: Path) -> None:
    payload = build_strategy_budget_release({"alpha": 0.5}, valid_from="2026-09-01")
    bad_hex = dict(payload)
    bad_hex["decision_sha256"] = "X" * 64
    bad_hex["portfolio_release_id"] = "pr-" + "X" * 20
    bad_path = tmp_path / "bad_hex.json"
    bad_path.write_text(json.dumps(bad_hex), encoding="utf-8")
    with pytest.raises(ValueError, match="identity/hash"):
        load_portfolio_release(bad_path)

    # Tampered allocation keeping original decision_sha256 must fail when verify_decision_sha=True
    tampered = json.loads(json.dumps(payload))
    tampered["allocations"][0]["allocation"] = 0.9
    tampered["cash_weight"] = 0.1
    tampered["audit"]["total_allocation"] = 0.9
    tampered_path = tmp_path / "tampered.json"
    tampered_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(ValueError, match="canonical"):
        load_portfolio_release(tampered_path, verify_decision_sha=True)

    # Untampered release passes verify_decision_sha=True regardless of key order
    clean_path = tmp_path / "clean.json"
    clean_path.write_text(json.dumps(payload, sort_keys=False), encoding="utf-8")
    loaded = load_portfolio_release(clean_path, verify_decision_sha=True)
    assert loaded.decision_sha256 == payload["decision_sha256"]


# ---------------------------------------------------------------------------
# A01-02 (P0): Approval & validity boundary enforcement across book/paper/CI
# ---------------------------------------------------------------------------
def test_a01_02_rehearsal_with_release_requires_approval(tmp_path: Path) -> None:
    cfg = run_config("unified_portfolio_v1", project_root=Path(__file__).resolve().parents[1])
    enabled_id = next(a.strategy_id for a in cfg.allocations if a.enabled)
    payload = build_strategy_budget_release(
        {enabled_id: 0.25}, valid_from="2026-09-01", valid_until="2026-09-30",
    )
    rel_path = tmp_path / "portfolio_release.json"
    rel_path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(RuntimeError, match="approval"):
        run_paper_daily(
            root=tmp_path,
            project_root=Path(__file__).resolve().parents[1],
            output_root=tmp_path / "out",
            run_id="rehearsal_bypass_test",
            trade_date="2026-09-08",
            history_start="2026-08-01",
            strategy_ids=None,
            config=cfg,
            book_kind="REHEARSAL",
            portfolio_release_path=rel_path,
            portfolio_approval_path=None,
        )


def test_a01_02_init_book_and_require_book_enforce_as_of_and_forward_approval(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    (project / "src").mkdir(parents=True)
    (project / "src" / "m.py").write_text("X = 1\n", encoding="utf-8")
    profile = tmp_path / "profile.yaml"
    profile.write_text("name: test\n", encoding="utf-8")
    rel_path, app_path = _write_release_and_approval(
        tmp_path, valid_from="2026-09-01", valid_until="2026-09-10",
    )

    # Expired release at first_eligible_trade_date must be rejected at init_book
    with pytest.raises(ValueError, match="not valid"):
        init_book(
            tmp_path / "book_expired",
            project_root=project,
            profile_path=profile,
            strategy_ids=["e5c"],
            book_kind="FORWARD",
            first_eligible_trade_date="2026-09-20",
            history_start="2026-08-01",
            execution_contract={"one_way_cost": 0.001},
            portfolio_release_path=rel_path,
            portfolio_approval_path=app_path,
        )

    # FORWARD init_book with portfolio_release_path but no approval must fail closed
    with pytest.raises(RuntimeError, match="approval"):
        init_book(
            tmp_path / "book_no_approval",
            project_root=project,
            profile_path=profile,
            strategy_ids=["e5c"],
            book_kind="FORWARD",
            first_eligible_trade_date="2026-09-05",
            history_start="2026-08-01",
            execution_contract={"one_way_cost": 0.001},
            portfolio_release_path=rel_path,
        )

    # Valid FORWARD init_book succeeds and require_book rejects expired as_of
    book_dir = tmp_path / "book_ok"
    init_book(
        book_dir,
        project_root=project,
        profile_path=profile,
        strategy_ids=["e5c"],
        book_kind="FORWARD",
        first_eligible_trade_date="2026-09-05",
        history_start="2026-08-01",
        execution_contract={"one_way_cost": 0.001},
        portfolio_release_path=rel_path,
        portfolio_approval_path=app_path,
    )
    with pytest.raises(ValueError, match="not valid"):
        require_book(
            book_dir,
            project_root=project,
            profile_path=profile,
            strategy_ids=["e5c"],
            require_forward=True,
            portfolio_release_path=rel_path,
            portfolio_approval_path=app_path,
            as_of="2026-09-20",
        )


def test_a01_02_ci_script_rejects_partial_release_without_approval() -> None:
    script = Path(__file__).resolve().parents[1] / "scripts" / "run_daily_paper_ci.py"
    source = script.read_text(encoding="utf-8")
    assert "elif release_path is not None or approval_path is not None:" in source


# ---------------------------------------------------------------------------
# A01-03 (P1): Strict date parsing, inverted window, bool/string coercion, approved_at
# ---------------------------------------------------------------------------
def test_a01_03_rejects_garbage_dates_inverted_window_and_bool_coercion(tmp_path: Path) -> None:
    payload = build_strategy_budget_release(
        {"alpha": 0.5}, valid_from="2026-09-01", valid_until="2026-09-30",
    )

    # 1. Garbage suffix after YYYY-MM-DD
    bad_date = json.loads(json.dumps(payload))
    bad_date["valid_until"] = "2026-09-30T99:99:99GARBAGE"
    p1 = tmp_path / "bad_date.json"
    p1.write_text(json.dumps(bad_date), encoding="utf-8")
    with pytest.raises(ValueError, match="validity dates"):
        load_portfolio_release(p1)

    # 2. Inverted window valid_until < valid_from (even with as_of=None)
    inverted = json.loads(json.dumps(payload))
    inverted["valid_from"] = "2026-09-30"
    inverted["valid_until"] = "2026-09-01"
    p2 = tmp_path / "inverted.json"
    p2.write_text(json.dumps(inverted), encoding="utf-8")
    with pytest.raises(ValueError, match="valid_until"):
        load_portfolio_release(p2)

    # 3. bool allocation (True -> 1.0) & string selected ("false" -> True)
    bool_alloc = json.loads(json.dumps(payload))
    bool_alloc["allocations"][0]["allocation"] = True
    bool_alloc["cash_weight"] = 0.0
    bool_alloc["audit"]["total_allocation"] = 1.0
    p3 = tmp_path / "bool_alloc.json"
    p3.write_text(json.dumps(bool_alloc), encoding="utf-8")
    with pytest.raises(ValueError, match="allocation"):
        load_portfolio_release(p3)

    str_sel = json.loads(json.dumps(payload))
    str_sel["allocations"][0]["selected"] = "false"
    p4 = tmp_path / "str_sel.json"
    p4.write_text(json.dumps(str_sel), encoding="utf-8")
    with pytest.raises(ValueError, match="selected"):
        load_portfolio_release(p4)

    # 4. Malformed approved_at timestamp
    rel_path, app_path = _write_release_and_approval(tmp_path)
    release = load_portfolio_release(rel_path)
    bad_app = json.loads(app_path.read_text(encoding="utf-8"))
    bad_app["approved_at"] = "not-a-timestamp"
    bad_app_path = tmp_path / "bad_app.json"
    bad_app_path.write_text(json.dumps(bad_app), encoding="utf-8")
    with pytest.raises(ValueError, match="approved_at"):
        load_portfolio_approval(bad_app_path, release)


# ---------------------------------------------------------------------------
# A01-04 (P1): portfolio_session_check empty fills + missing manifest contract
# ---------------------------------------------------------------------------
def test_a01_04_portfolio_session_check_blocks_empty_fills_with_orders_and_missing_contract(
    tmp_path: Path,
) -> None:
    app = default_app_config(tmp_path)
    prior = tmp_path / "sessions" / "trade_date=2026-09-07"
    prior.mkdir(parents=True)
    pd.DataFrame([{"stock_code": "sh.600000", "requested_notional": 10000.0}]).to_parquet(
        prior / "planned_orders.parquet", index=False,
    )
    session = tmp_path / "sessions" / "trade_date=2026-09-08"
    session.mkdir(parents=True)
    (session / "manifest.json").write_text(
        json.dumps({
            "status": "COMPLETE",
            "book_kind": "FORWARD",
            "runtime_config_id": app.daily.portfolio_profile,
        }),
        encoding="utf-8",
    )
    pd.DataFrame(columns=["requested_notional", "filled_notional", "reject_reason"]).to_parquet(
        session / "fills.parquet", index=False,
    )
    res = portfolio_session_check(session, app)
    assert res["status"] == "BLOCK"
    assert "empty_fills_with_prior_planned_orders" in res["errors"]
    assert "missing_portfolio_release" in res["errors"]
    assert "missing_portfolio_approval" in res["errors"]


# ---------------------------------------------------------------------------
# A01-05 (P1): fpe_context fails closed on missing strategy_id & valid_until < as_of
# ---------------------------------------------------------------------------
def test_a01_05_fpe_context_rejects_missing_strategy_id_and_expired_valid_until() -> None:
    bad_plan = pd.DataFrame([{"sid": "alpha", "enabled": False, "weight_multiplier": 0.0}])
    with pytest.raises(ValueError, match="strategy_id"):
        export_strategy_runtime_context(
            strategy_ids=["e5c"],
            as_of="2026-09-08T15:00:00+08:00",
            known_at="2026-09-08T15:00:00+08:00",
            activation_plan=bad_plan,
        )

    with pytest.raises(ValueError, match="valid_until"):
        export_strategy_runtime_context(
            strategy_ids=["e5c"],
            as_of="2026-09-08T15:00:00+08:00",
            known_at="2026-09-08T15:00:00+08:00",
            valid_until="2026-09-07T15:00:00+08:00",
        )


# ---------------------------------------------------------------------------
# A01-07 (P1): coordination API version check & commands discovery + no shadow
# ---------------------------------------------------------------------------
def test_a01_07_coordination_checks_api_version_and_commands_discovers_safely(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    class _BadCoordinator:
        plugin_api_version = "999"

        def coordinate_signals(self, core_signals, staging):
            return core_signals, []

    fake_ep = EntryPoint(name="bad", value="bad.mod:coord", group="short_alpha_admission.coordination")
    monkeypatch.setattr(plugin_coordination, "discover", lambda group: [fake_ep])
    monkeypatch.setattr(plugin_coordination, "load", lambda ep: _BadCoordinator())
    with pytest.raises(PluginCompatibilityError):
        plugin_coordination.coordinate_signals(tmp_path, {}, tmp_path)

    # Custom command entry point is discovered
    extra_ep = EntryPoint(name="custom-audit", value="some.pkg:main", group=plugin_commands.COMMAND_GROUP)
    monkeypatch.setattr(plugin_commands, "discover", lambda group: [extra_ep])
    assert "custom-audit" in plugin_commands.command_entry_points()

    # Shadowing a built-in command must fail closed
    shadow_ep = EntryPoint(name="daily", value="evil.pkg:main", group=plugin_commands.COMMAND_GROUP)
    monkeypatch.setattr(plugin_commands, "discover", lambda group: [shadow_ep])
    with pytest.raises(RuntimeError, match="shadow"):
        plugin_commands.command_entry_points()


# ---------------------------------------------------------------------------
# A01-08 (P1): plugin_metadata hashes whole package when entry point is submodule
# ---------------------------------------------------------------------------
def test_a01_08_plugin_metadata_hashes_package_submodules(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    pkg_dir = tmp_path / "dummy_plugin_pkg"
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "registry.py").write_text("VAL = 1\n", encoding="utf-8")
    (pkg_dir / "helper.py").write_text("LOGIC = 'v1'\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))

    ep = EntryPoint(name="cat", value="dummy_plugin_pkg.registry:VAL", group="test.group")
    h1 = plugin_metadata(ep, object())["source_hash"]
    (pkg_dir / "helper.py").write_text("LOGIC = 'v2_changed'\n", encoding="utf-8")
    h2 = plugin_metadata(ep, object())["source_hash"]
    assert h1 and h2 and h1 != h2


# ---------------------------------------------------------------------------
# A01-10 & A01-11 (P1): analysis_v2 bridge transitive import, version gate, rf=0.0, NaN-safe
# ---------------------------------------------------------------------------
def test_a01_10_11_analysis_v2_bridge_handles_transitive_import_version_and_nan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Transitive ModuleNotFoundError (e.g., missing quant_core inside analysis_v2) -> OptionalDependencyMissing -> None
    fake_pkg = types.ModuleType("analysis_v2")
    fake_integ = types.ModuleType("analysis_v2.integrations")
    fake_sa = types.ModuleType("analysis_v2.integrations.short_alpha")

    def _boom_import():
        raise ModuleNotFoundError("No module named 'quant_core'", name="quant_core")

    class _RaisingModule(types.ModuleType):
        def __getattr__(self, item):
            _boom_import()

    monkeypatch.setitem(sys.modules, "analysis_v2", fake_pkg)
    monkeypatch.setitem(sys.modules, "analysis_v2.integrations", fake_integ)
    monkeypatch.setitem(sys.modules, "analysis_v2.integrations.short_alpha", _RaisingModule("analysis_v2.integrations.short_alpha"))
    assert analysis_v2_bridge.optional_contract_info() is None
    assert analysis_v2_bridge.optional_calculate_metrics(pd.Series([0.01, -0.01])) is None

    # 2. Version drift must fail closed
    class _Info:
        package_version = "9.9.9"
        api_version = "1.0"

    fake_sa.get_contract_info = lambda: _Info()
    monkeypatch.setitem(sys.modules, "analysis_v2.integrations.short_alpha", fake_sa)
    with pytest.raises(RuntimeError, match="2.0.1"):
        analysis_v2_bridge.contract_info()

    # 3. Valid version passes risk_free_rate=0.0 explicitly and sanitizes NaN/Inf to None
    class _GoodInfo:
        package_version = "2.0.1"
        api_version = "1.0"

    captured_kwargs: dict[str, object] = {}

    class _RawMetrics:
        def __init__(self) -> None:
            self.total_return = 0.05
            self.calmar_ratio = float("nan")
            self.sortino_ratio = float("inf")

    def _fake_calc(values, **kwargs):
        captured_kwargs.update(kwargs)
        return _RawMetrics()

    fake_sa.get_contract_info = lambda: _GoodInfo()
    fake_sa.calculate_metrics = _fake_calc
    res = analysis_v2_bridge.calculate_metrics(pd.Series([0.01, 0.02]))
    assert captured_kwargs.get("risk_free_rate") == 0.0
    assert res.total_return == pytest.approx(0.05)
    assert res.calmar_ratio is None
    assert res.sortino_ratio is None
    # Must serialize as strict RFC 8259 JSON (allow_nan=False)
    serialized = json.dumps(res.__dict__, allow_nan=False)
    assert "NaN" not in serialized and "Infinity" not in serialized
