from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import yaml

from short_alpha_admission_extensions.config import ConfigCatalog
from short_alpha_admission_extensions.registry import build_registry
from short_alpha_admission_extensions.strategies.csi500_micro_brar_gate_30d import (
    STRATEGY_ID as MICRO_BRAR_ID,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_live_attack_v0100_profile_card_caps_and_isolation() -> None:
    assert "live_attack_v0100" in ConfigCatalog.profile_ids()
    cfg = ConfigCatalog.run_config("live_attack_v0100", project_root=PROJECT_ROOT)
    registry = build_registry(PROJECT_ROOT)

    active = [s for s in cfg.allocations if float(s.allocation) > 0]
    shadow = [s for s in cfg.allocations if float(s.allocation) == 0]
    assert len(active) == 5
    assert len(shadow) == 6

    total_alloc = sum(float(s.allocation) for s in active)
    assert abs(total_alloc - 0.90) < 1e-9

    # Zero overlap with v0.1.42 defensive anchors
    defensive_anchors = {
        "csi300_low_beta_buf_v1",
        "zz1800_div_lowto_capwt_30d_v1",
        "l3a_div_roe_trend_buf_v1",
    }
    active_ids = {s.strategy_id for s in active}
    assert active_ids.isdisjoint(defensive_anchors)

    # Zero ETFs in active sleeves and strict strategy card max_portfolio_weight compliance
    for s in active:
        assert "etf" not in s.strategy_id.lower()
        spec = registry[s.strategy_id]
        card = yaml.safe_load(Path(spec.card_path).read_text(encoding="utf-8"))
        cap = float((card.get("risk_budget") or {}).get("max_portfolio_weight", 0.0))
        assert float(s.allocation) <= cap + 1e-9, f"{s.strategy_id}: {s.allocation} > cap {cap}"


def test_run_daily_paper_ci_pure_equity_profiles_cover_v0142_v0143_and_atk() -> None:
    from scripts.run_daily_paper_ci import CSI300_PROFILES, PROFILE_LABELS, PURE_EQUITY_PROFILES, STRATEGY_LABELS

    assert {"live_pure_equity_v0142", "live_pure_equity_v0143", "live_attack_v0100"} <= PURE_EQUITY_PROFILES
    assert PURE_EQUITY_PROFILES <= CSI300_PROFILES
    assert {"live_ortho_hybrid_v0141", "live_ortho_hybrid_v0143"} <= CSI300_PROFILES - PURE_EQUITY_PROFILES
    assert MICRO_BRAR_ID in STRATEGY_LABELS
    assert PROFILE_LABELS["live_pure_equity_v0143"].startswith("v0.1.43-A ")
    assert PROFILE_LABELS["live_ortho_hybrid_v0143"].startswith("v0.1.43-B ")


def test_scheduled_rehearsal_research_exceptions_are_exact() -> None:
    registry = build_registry(PROJECT_ROOT)
    approved = {
        (profile, sid)
        for sid, spec in registry.items()
        for profile in spec.metadata.get("rehearsal_profiles", ())
    }
    required = set()
    for fp in (PROJECT_ROOT / ".github/workflows").glob("daily_paper*.yml"):
        job = next(iter(yaml.safe_load(fp.read_text())["jobs"].values()))
        profile = job["env"].get("PROFILE")
        if not profile or profile != job["env"].get("DEFAULT_BOOK"):
            continue
        cfg = ConfigCatalog.run_config(profile, project_root=PROJECT_ROOT)
        for item in cfg.allocations:
            if item.enabled and item.allocation > 0 and registry[item.strategy_id].metadata.get("evaluation_mode") == "factor_research":
                required.add((profile, item.strategy_id))
    assert approved == required
    assert len(approved) == 13


def test_all_paper_workflows_have_disjoint_crons_and_distinct_ledger_tags() -> None:
    wf_dir = PROJECT_ROOT / ".github/workflows"
    files = sorted(wf_dir.glob("daily_paper*.yml"))
    assert any(f.name == "daily_paper_atk_v0100.yml" for f in files)
    seen_crons: dict[str, str] = {}
    seen_tags: dict[str, str] = {}
    for fp in files:
        doc = yaml.safe_load(fp.read_text(encoding="utf-8"))
        on_block = doc.get("on") or doc.get(True) or {}
        for item in on_block.get("schedule", []):
            cron = item["cron"]
            assert cron not in seen_crons, f"Cron collision {cron} between {seen_crons[cron]} and {fp.name}"
            seen_crons[cron] = fp.name
        for job in (doc.get("jobs") or {}).values():
            tag = (job.get("env") or {}).get("LEDGER_TAG")
            if tag:
                assert tag not in seen_tags, f"Duplicate LEDGER_TAG {tag} between {seen_tags[tag]} and {fp.name}"
                seen_tags[tag] = fp.name

    v42_text = (wf_dir / "daily_paper_v0142.yml").read_text(encoding="utf-8")
    assert "The 40 ledger already exists" not in v42_text


def test_atk_v0100_fpe_runner_smoke() -> None:
    r = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts/run_atk_v0100_backtest_and_fpe.py"), "--smoke"],
        cwd=str(PROJECT_ROOT),
        env={
            **os.environ,
            "PYTHONPATH": f"{PROJECT_ROOT / 'src'}:{PROJECT_ROOT / 'extensions/src'}",
        },
        capture_output=True,
        text=True,
        check=True,
    )
    assert '"status": "SMOKE_PASS"' in r.stdout
