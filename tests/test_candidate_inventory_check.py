from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from ops.candidate_inventory_check import check_candidate_inventory
from short_alpha_admission.config import load_config


PROJECT = Path(__file__).resolve().parents[1]
PROFILE = (
    PROJECT
    / "extensions"
    / "src"
    / "short_alpha_admission_extensions"
    / "resources"
    / "profiles"
    / "forward_paper_candidates_v3.yaml"
)


def _write_sessions(root: Path, trade_date: str) -> None:
    for allocation in load_config(PROFILE, project_root=PROJECT).allocations:
        session = root / f"candidate_{allocation.strategy_id}" / "sessions" / f"trade_date={trade_date}"
        session.mkdir(parents=True)
        (session / "manifest.json").write_text(json.dumps({"status": "COMPLETE"}), encoding="utf-8")
        status = "NOT_RUN" if allocation.run_state not in {"ACTIVE", "SHADOW"} else "READY"
        pd.DataFrame([{
            "strategy_id": allocation.strategy_id,
            "run_state": allocation.run_state,
            "status": status,
            "reason": "",
        }]).to_csv(session / "strategy_status.csv", index=False)


def test_candidate_inventory_check_rejects_inventory_only_execution(tmp_path: Path) -> None:
    trade_date = "2026-07-22"
    _write_sessions(tmp_path, trade_date)
    result = check_candidate_inventory(tmp_path, "candidate", PROFILE, trade_date)
    assert result["status"] == "FAIL"
    assert result["expected_strategy_count"] == 104
    assert result["observed_strategy_count"] == 96
    assert any("inventory_only_session_exists" in item for item in result["inventory_errors"])


def test_candidate_inventory_check_rejects_failed_strategy(tmp_path: Path) -> None:
    trade_date = "2026-07-22"
    _write_sessions(tmp_path, trade_date)
    for allocation in load_config(PROFILE, project_root=PROJECT).allocations:
        if allocation.is_inventory_only:
            session = tmp_path / f"candidate_{allocation.strategy_id}" / "sessions" / f"trade_date={trade_date}"
            for path in session.iterdir():
                path.unlink()
            session.rmdir()
    failed = tmp_path / "candidate_e5c" / "sessions" / f"trade_date={trade_date}" / "strategy_status.csv"
    frame = pd.read_csv(failed)
    frame.loc[:, "status"] = "FAILED"
    frame.to_csv(failed, index=False)
    result = check_candidate_inventory(tmp_path, "candidate", PROFILE, trade_date)
    assert result["status"] == "FAIL"
    assert result["inventory_status"] == "PASS"
    assert result["health_status"] == "FAIL"
    assert any(error.startswith("strategy_failures:e5c:FAILED") for error in result["health_errors"])


def test_inventory_only_rows_do_not_require_synthetic_not_run_sessions(tmp_path: Path) -> None:
    trade_date = "2026-07-22"
    _write_sessions(tmp_path, trade_date)
    for allocation in load_config(PROFILE, project_root=PROJECT).allocations:
        if allocation.is_inventory_only:
            session = tmp_path / f"candidate_{allocation.strategy_id}" / "sessions" / f"trade_date={trade_date}"
            for path in session.iterdir():
                path.unlink()
            session.rmdir()
    result = check_candidate_inventory(tmp_path, "candidate", PROFILE, trade_date)
    assert result["status"] == "PASS"
    assert result["observed_strategy_count"] == 96
    assert set(result["inventory_only_strategy_ids"]) == {
        "cascade_regime_v1",
        "e5c_e6_gate_60_40",
        "industry_heat",
        "industry_heat_v2",
        "lhb_inst_buy_top30",
        "micro_cap_core_v2",
        "moneyflow_repair",
        "pead_profit_gap_v1",
    }


def test_candidate_inventory_check_rejects_status_book_swap(tmp_path: Path) -> None:
    trade_date = "2026-07-22"
    _write_sessions(tmp_path, trade_date)
    for allocation in load_config(PROFILE, project_root=PROJECT).allocations:
        if allocation.is_inventory_only:
            session = tmp_path / f"candidate_{allocation.strategy_id}" / "sessions" / f"trade_date={trade_date}"
            for path in session.iterdir():
                path.unlink()
            session.rmdir()
    path = tmp_path / "candidate_e5c" / "sessions" / f"trade_date={trade_date}" / "strategy_status.csv"
    frame = pd.read_csv(path)
    frame.loc[0, "strategy_id"] = "industry_heat"
    frame.to_csv(path, index=False)
    result = check_candidate_inventory(tmp_path, "candidate", PROFILE, trade_date)
    assert result["status"] == "FAIL"
    assert "e5c:strategy_status_book_mismatch" in result["inventory_errors"]


def test_candidate_inventory_check_rejects_a_consolidated_book(tmp_path: Path) -> None:
    trade_date = "2026-07-22"
    combined = tmp_path / "candidate_20260722" / "sessions" / f"trade_date={trade_date}"
    combined.mkdir(parents=True)
    (combined / "manifest.json").write_text(json.dumps({"status": "COMPLETE"}), encoding="utf-8")
    pd.DataFrame([
        {"strategy_id": "e5c", "run_state": "ACTIVE", "status": "READY", "reason": ""},
        {"strategy_id": "industry_heat", "run_state": "ACTIVE", "status": "NO_SIGNAL", "reason": ""},
    ]).to_csv(combined / "strategy_status.csv", index=False)

    result = check_candidate_inventory(tmp_path, "candidate", PROFILE, trade_date)

    assert result["status"] == "FAIL"
    assert any("combined_book_not_allowed" in item for item in result["inventory_errors"])
