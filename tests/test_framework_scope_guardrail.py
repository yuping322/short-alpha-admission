"""Architectural scope guardrails for the converged L4 SAA core framework."""
from __future__ import annotations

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
