"""Architectural scope guardrails for the converged L4 SAA core framework."""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "short_alpha_admission"


def test_offline_review_and_admission_modules_removed() -> None:
    forbidden = [
        SRC / "workflows" / "admission.py",
        SRC / "workflows" / "integration.py",
        SRC / "workflows" / "review.py",
        SRC / "commands" / "admission.py",
        SRC / "commands" / "review.py",
        SRC / "reporting" / "builder.py",
        SRC / "reporting" / "renderer.py",
        SRC / "reporting" / "server.py",
        SRC / "reporting" / "source.py",
        SRC / "plugins" / "integrations.py",
        SRC / "artifacts" / "baseline.py",
    ]
    present = [str(p.relative_to(ROOT)) for p in forbidden if p.exists()]
    assert not present, f"Offline evaluation/admission modules must stay in strategy-evaluation: {present}"


def test_review_directory_contains_only_legacy_overlap_compat() -> None:
    review_files = sorted(p.name for p in (SRC / "review").glob("*.py"))
    assert review_files == ["__init__.py", "overlap.py"], (
        f"src/short_alpha_admission/review/ must only keep legacy overlap compat: {review_files}"
    )


def test_vendor_analysis_v2_removed() -> None:
    assert not (ROOT / "vendor" / "analysis_v2").exists() or not any(
        (ROOT / "vendor" / "analysis_v2").iterdir()
    )
    assert not (ROOT / "dependency" / "verify_analysis_v2.py").exists()


def test_scripts_directory_contains_only_operational_paper_scripts() -> None:
    forbidden_prefixes = ("research_", "replay_", "probe_", "compare_", "eval_", "audit_", "prepare_", "summarize_", "verify_")
    offending = [
        p.name
        for p in sorted((ROOT / "scripts").glob("*.py"))
        if p.name.startswith(forbidden_prefixes)
    ]
    assert not offending, f"Offline research scripts do not belong in SAA scripts/: {offending}"


def test_cli_exposes_only_online_operational_commands() -> None:
    from short_alpha_admission.plugins.commands import BUILTIN_COMMANDS

    assert set(BUILTIN_COMMANDS) == {"daily", "data-refresh", "paper"}


def test_dependency_analysis_v2_lockfiles_removed() -> None:
    assert not (ROOT / "dependency" / "analysis_v2.lock.yaml").exists()
    assert not (ROOT / "dependency" / "analysis_v2_api_contract.md").exists()


def test_ci_workflow_does_not_invoke_removed_cli_commands() -> None:
    ci_text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "for command in daily data-refresh paper;" in ci_text
    assert "admission data-refresh" not in ci_text


def test_reusable_paper_callers_pass_safe_boolean_expressions() -> None:
    import yaml

    wf_dir = ROOT / ".github" / "workflows"
    reusable = yaml.safe_load((wf_dir / "_daily_paper_reusable.yml").read_text(encoding="utf-8"))
    assert "workflow_call" in (reusable.get("on") or reusable.get(True) or {})

    callers = 0
    for path in sorted(wf_dir.glob("daily_paper*.yml")):
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        for job in (doc.get("jobs") or {}).values():
            if job.get("uses") == "./.github/workflows/_daily_paper_reusable.yml":
                callers += 1
                params = job["with"]
                assert "== true" in str(params["initialize"]), f"{path.name} initialize must coerce null on schedule"
                if "warm_only" in params:
                    assert "== true" in str(params["warm_only"]), f"{path.name} warm_only must coerce null on schedule"
                assert "|| ''" in str(params["trade_date"]), f"{path.name} trade_date must default to empty string"
    assert callers == 9


def test_readme_has_no_removed_commands_or_analysis_v2_verifier() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "short-alpha-admission admission" not in readme
    assert "short-alpha-admission review" not in readme
    assert "verify_analysis_v2.py" not in readme


def test_regime_activation_plan_handles_non_dict_yaml_safely(tmp_path: Path) -> None:
    import pandas as pd
    from short_alpha_admission.workflows.regime import research_activation_plan

    bad_yaml = tmp_path / "bad_policy.yaml"
    bad_yaml.write_text("- not_a_dict\n- item2\n", encoding="utf-8")
    hist = pd.DataFrame([{"trade_date": "2026-12-18", "status": "NORMAL"}])
    out = research_activation_plan(hist, {"strat_a": "1.0"}, bad_yaml)
    assert len(out) == 1
    assert bool(out.iloc[0]["enabled"]) is False


def test_core_framework_uses_atomic_writes_only() -> None:
    import ast

    offending: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        if path.name == "files.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Attribute):
                attr = node.func.attr
                if attr in ("write_text", "write_bytes"):
                    offending.append(f"{path.relative_to(ROOT)}:{node.lineno} (.{attr})")
                elif attr == "to_parquet":
                    offending.append(f"{path.relative_to(ROOT)}:{node.lineno} (.to_parquet)")
                elif attr == "to_csv":
                    has_path = bool(node.args) or any(
                        kw.arg == "path_or_buf" and not (isinstance(kw.value, ast.Constant) and kw.value.value is None)
                        for kw in node.keywords
                    )
                    if has_path:
                        offending.append(f"{path.relative_to(ROOT)}:{node.lineno} (.to_csv with path)")
    assert not offending, f"Use atomic_write_text/csv/parquet or write_json instead of raw writes: {offending}"


def test_passport_verifier_fails_closed_on_binary_and_orphan_preset(tmp_path: Path) -> None:
    from short_alpha_admission.config.passport_verify import (
        enforce_admission_passport,
        verify_admission_passport,
    )

    corrupt = tmp_path / "binary_passport.json"
    corrupt.write_bytes(b"\x80\x81\xff\xfeinvalid-utf8")
    res = verify_admission_passport(corrupt)
    assert res.valid is False
    assert res.errors

    ok, payload = enforce_admission_passport(None, expected_preset="live_spear_v0300")
    assert ok is False
    assert payload["status"] == "BLOCKED"


def test_core_and_scripts_are_timezone_and_encoding_safe() -> None:
    import ast

    issues: list[str] = []
    for root_dir in (SRC, ROOT / "scripts"):
        for path in sorted(root_dir.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                if isinstance(node.func, ast.Attribute):
                    if node.func.attr == "utcnow":
                        issues.append(f"{path.relative_to(ROOT)}:{node.lineno} (utcnow)")
                    elif node.func.attr == "now" and not node.args and not node.keywords:
                        issues.append(f"{path.relative_to(ROOT)}:{node.lineno} (naive .now())")
                    elif (
                        node.func.attr == "today"
                        and isinstance(node.func.value, ast.Name)
                        and node.func.value.id in ("date", "datetime")
                    ):
                        issues.append(f"{path.relative_to(ROOT)}:{node.lineno} (local .today())")
                    elif node.func.attr == "read_text" and "encoding" not in {kw.arg for kw in node.keywords} and not node.args:
                        issues.append(f"{path.relative_to(ROOT)}:{node.lineno} (read_text no encoding)")
                is_open = (isinstance(node.func, ast.Name) and node.func.id == "open") or (
                    isinstance(node.func, ast.Attribute) and node.func.attr == "open"
                )
                if is_open:
                    mode = "r"
                    if isinstance(node.func, ast.Name) and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
                        mode = str(node.args[1].value)
                    elif isinstance(node.func, ast.Attribute) and len(node.args) >= 1 and isinstance(node.args[0], ast.Constant):
                        mode = str(node.args[0].value)
                    for kw in node.keywords:
                        if kw.arg == "mode" and isinstance(kw.value, ast.Constant):
                            mode = str(kw.value.value)
                    if "b" not in mode and "encoding" not in {kw.arg for kw in node.keywords}:
                        issues.append(f"{path.relative_to(ROOT)}:{node.lineno} (text open without encoding)")
    assert not issues, f"Timezone/encoding guardrail violations: {issues}"


def test_no_production_asserts_in_core_src() -> None:
    """Core runtime code must raise explicit exceptions instead of assert (stripped under -O)."""
    violations: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assert):
                violations.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert not violations, f"Production assert statements found in core src: {violations}"


def test_all_json_dumps_enforce_allow_nan_false() -> None:
    """All JSON serialization in core src and scripts must forbid illegal NaN/Infinity tokens."""
    violations: list[str] = []
    for root in (SRC, ROOT / "scripts"):
        if not root.exists():
            continue
        for path in sorted(root.rglob("*.py")):
            if path.name == "files.py" and path.parent.name == "infrastructure":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if (
                        isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "json"
                        and node.func.attr in {"dumps", "dump"}
                    ):
                        kw = {k.arg: k.value for k in node.keywords}
                        val = kw.get("allow_nan")
                        is_false = isinstance(val, ast.Constant) and val.value is False
                        if not is_false:
                            violations.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert not violations, f"Unprotected json.dumps/dump without allow_nan=False: {violations}"


def test_no_nan_truthiness_traps_in_core_or_scripts() -> None:
    """Forbid `to_numeric(...) or 0` / `float(... or 0.0)` traps where NaN evaluates truthy."""
    import re

    pattern = re.compile(r"(to_numeric|float\().*\bor\s+0(\.0)?\b")
    violations: list[str] = []
    for root in (SRC, ROOT / "scripts"):
        if not root.exists():
            continue
        for path in sorted(root.rglob("*.py")):
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if pattern.search(line):
                    violations.append(f"{path.relative_to(ROOT)}:{lineno}: {line.strip()}")
    assert not violations, f"NaN truthiness trap found: {violations}"


def test_numeric_and_strict_json_primitives(tmp_path: Path) -> None:
    """Verify safe_float/safe_int/canonical_json_dumps/atomic_write_json/read_json_dict edge cases."""
    import json
    import math
    import pytest
    from short_alpha_admission.infrastructure.files import (
        atomic_write_json,
        canonical_json_dumps,
        read_json_dict,
        safe_float,
        safe_int,
    )

    assert safe_float(float("nan"), 1.5) == 1.5
    assert safe_float(float("inf"), 0.0) == 0.0
    assert safe_float(None, -1.0) == -1.0
    assert safe_float(True, 0.0) == 0.0
    assert safe_float("bad", 2.0) == 2.0
    assert safe_float("3.25", 0.0) == 3.25

    assert safe_int(float("nan"), 7) == 7
    assert safe_int(float("-inf"), 0) == 0
    assert safe_int(None, 5) == 5
    assert safe_int(True, 0) == 0
    assert safe_int("4.6", 0) == 5

    with pytest.raises(ValueError):
        canonical_json_dumps({"x": float("nan")})

    sanitized = canonical_json_dumps({"x": float("nan"), "y": [float("inf"), 1.0]}, sanitize_non_finite=True)
    assert json.loads(sanitized) == {"x": None, "y": [None, 1.0]}

    out = tmp_path / "strict.json"
    atomic_write_json(out, {"ok": True, "val": math.pi})
    assert read_json_dict(out) == {"ok": True, "val": math.pi}

    bad = tmp_path / "list.json"
    bad.write_text("[1, 2, 3]", encoding="utf-8")
    assert read_json_dict(bad, default={"status": "FAILED"}) == {"status": "FAILED"}
    with pytest.raises(ValueError):
        read_json_dict(bad)


def test_account_allocators_reject_nan_negative_and_preserve_conservation() -> None:
    """_allocate and _allocate_fee must handle NaN/negative/Inf weights without INT64_MIN or NaN leaks."""
    import math
    import pandas as pd
    from short_alpha_admission.paper.account import _allocate, _allocate_fee

    # NaN / negative weights must never produce INT64_MIN or negative shares
    shares = _allocate(1000, pd.Series([0.5, float("nan"), -0.2, 0.5]))
    assert shares == [500, 0, 0, 500]
    assert sum(shares) == 1000
    assert _allocate(1000, pd.Series([float("nan"), -1.0, 0.0])) == [0, 0, 0]

    # _allocate_fee must conserve total_fee and never assign residual to 0-weight trailing legs
    fees = _allocate_fee(10.0, [1.0, 1.0, 1.0, 0.0])
    assert fees[3] == 0.0
    assert math.isclose(sum(fees), 10.0, rel_tol=1e-12, abs_tol=1e-12)
    assert _allocate_fee(10.0, [float("nan"), 100.0]) == [0.0, 10.0]
    assert _allocate_fee(float("nan"), [100.0, 200.0]) == [0.0, 0.0]


def test_portfolio_passport_enforces_expected_preset(tmp_path: Path) -> None:
    """portfolio_passport/1.0 must fail closed when expected_preset does not match."""
    import json
    from short_alpha_admission.config.passport_verify import verify_admission_passport

    pp = tmp_path / "portfolio_passport.json"
    pp.write_text(
        json.dumps({
            "schema_version": "portfolio_passport/1.0",
            "verdict": "PASS",
            "portfolio_id": "live_spear_v0300",
        }),
        encoding="utf-8",
    )
    assert verify_admission_passport(pp, expected_preset="live_spear_v0300").valid
    mismatch = verify_admission_passport(pp, expected_preset="live_attack_v0201")
    assert not mismatch.valid
    assert any("does not match" in err for err in mismatch.errors)


def test_reconcile_handles_none_returns_missing_fill_cols_and_subtracts_slippage() -> None:
    """paper_deviation_attribution must subtract slippage even without fills and tolerate None/missing fill cols."""
    import pandas as pd
    import pytest
    from short_alpha_admission.paper.reconcile import paper_deviation_attribution

    pnl = pd.DataFrame([
        {
            "strategy_id": "s1",
            "trade_date": "2026-06-02",
            "net_return": 0.008,
            "model_return": 0.010,
            "paper_slippage_pnl_impact": 0.002,
        },
        {
            "strategy_id": "s1",
            "trade_date": "2026-06-03",
            "net_return": None,
            "model_return": None,
        },
    ])
    # Missing strategy_id / entry_date columns in paper_fills must not raise KeyError
    bad_fills = pd.DataFrame([{"foo": 1}])
    attr = paper_deviation_attribution(pnl, paper_fills=bad_fills)
    assert len(attr) == 2
    assert float(attr.iloc[0]["total_gap"]) == pytest.approx(-0.002, abs=1e-12)
    assert float(attr.iloc[0]["slippage_contribution"]) == pytest.approx(-0.002, abs=1e-12)
    assert float(attr.iloc[0]["unexplained"]) == pytest.approx(0.0, abs=1e-12)
    assert pd.isna(attr.iloc[1]["unexplained"])


def test_zero_external_research_framework_imports_in_core_and_extensions() -> None:
    """Neither SAA core src/ nor extensions/ may import external research frameworks."""
    bridge = (
        ROOT
        / "extensions"
        / "src"
        / "short_alpha_admission_extensions"
        / "integrations"
        / "analysis_v2_bridge.py"
    )
    assert not bridge.exists(), f"Legacy analysis_v2 bridge must remain removed: {bridge}"

    forbidden = ("analysis_v2", "qsearch", "strategy_builder", "fpe", "factor_evaluation")
    ext_src = ROOT / "extensions" / "src" / "short_alpha_admission_extensions"
    violations: list[str] = []
    for base in (SRC, ext_src):
        for py_file in sorted(base.rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                mods: list[str] = []
                if isinstance(node, ast.Import):
                    mods = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    mods = [node.module]
                for mod in mods:
                    if any(mod == pkg or mod.startswith(f"{pkg}.") for pkg in forbidden):
                        violations.append(f"{py_file.relative_to(ROOT)}:{node.lineno} imports {mod}")
    assert not violations, f"Forbidden external research framework imports found: {violations}"

