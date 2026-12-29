"""Cross-repo admission contract regression tests (SE -> SB -> SAA).

Verifies that:
1. A StrategyPassport missing passport_sha256 or preset_results is rejected by
   strategy-evaluation, strategy-builder, SAA passport_verify, and SAA builder_handover.
2. Tampered passport_sha256, missing/expired expires_at, inconsistent reasons /
   rejected_presets / passed flags are rejected end-to-end.
3. Unknown handover_schema values fail closed in card_loader.
4. Observation-only builder handovers and unadmitted evidence cannot be upgraded
   to formal allocation (> 0) in control.allocation.resolve_base_allocations.
5. A fully valid SE-issued StrategyPassport flows cleanly from SE -> SB -> SAA
   observation mode (allocation=0.0, role='Window').
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from short_alpha_admission.config.card_loader import StrategyCard, resolve_observation_card
from short_alpha_admission.config.passport_verify import verify_admission_passport
from short_alpha_admission.contracts.signals import normalise_signals, validate_signals
from short_alpha_admission.control.allocation import resolve_base_allocations
from short_alpha_admission.infrastructure.files import sha256_file
from short_alpha_admission_extensions import builder_handover as bridge
from short_alpha_admission_extensions.profile_registry import register_profile, unregister_profile


def test_signal_date_is_a_shanghai_calendar_date_even_before_0800() -> None:
    signals = normalise_signals(pd.DataFrame({
        "signal_date": ["2025-02-06"], "stock_code": ["sh.600000"],
        "known_at": ["2025-02-06T07:30:00+08:00"],
    }), "example", "1", 1, "window", "local_contract_v1", "example")
    validate_signals(signals)
    signals["decision_at"] = pd.Timestamp("2025-02-07T07:59:00+08:00")
    with pytest.raises(ValueError, match="decision_at must be on the signal date"):
        validate_signals(signals)
    signals["known_at"] = pd.Timestamp("2025-02-06T23:30:00Z")
    with pytest.raises(ValueError, match="known_at must be on the signal date"):
        validate_signals(signals)


def _compute_canonical_passport_sha(payload: dict) -> str:
    body = {k: v for k, v in payload.items() if k != "passport_sha256"}
    canonical = json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str, allow_nan=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _valid_passport_dict(
    *,
    strategy_id: str = "demo_strat",
    preset: str = "std",
    logic_sha256: str = "a" * 64,
    now: datetime | None = None,
) -> dict:
    ref = now or datetime.now(timezone.utc)
    payload = {
        "schema_version": "strategy_passport/1.0",
        "mode": "entrypoint",
        "verdict": "PASS",
        "strategy_id": strategy_id,
        "version": "1.0.0",
        "family_id": "demo_family",
        "track": "low_freq",
        "orthogonality_scope": "incremental",
        "logic_sha256": logic_sha256,
        "bundle_version": "v2026.12",
        "manifest_commit": "abc1234",
        "trial_count": 3,
        "approved_presets": [preset],
        "rejected_presets": {},
        "preset_results": {
            preset: {
                "preset": preset,
                "passed": True,
                "weights_sha256": "f" * 64,
                "fill_ratio_50w": 0.96,
                "fill_ratio_100w": 0.98,
                "excess_cagr_2x": 0.14,
                "ann_turnover_1way": 3.0,
                "nw_alpha_ann": 0.15,
                "nw_tstat": 2.5,
                "pbo_cscv": 0.2,
                "dsr": 0.9,
                "max_corr": 0.2,
                "delta_sharpe_full": 0.1,
                "delta_mdd_full": -0.01,
                "delta_sharpe_fpe": 0.08,
            }
        },
        "recommended_weight_range": [0.05, 0.15],
        "soft_warnings": [],
        "reasons": [],
        "issued_at": (ref - timedelta(hours=1)).isoformat(),
        "expires_at": (ref + timedelta(days=30)).isoformat(),
    }
    payload["passport_sha256"] = _compute_canonical_passport_sha(payload)
    return payload


def test_counterexample_missing_passport_sha_and_preset_results_rejected_by_saa(tmp_path: Path) -> None:
    """P0-2 counterexample: passport missing passport_sha256 and preset_results MUST fail."""
    now = datetime.now(timezone.utc)
    incomplete = _valid_passport_dict(now=now)
    del incomplete["passport_sha256"]
    del incomplete["preset_results"]
    pp = tmp_path / "incomplete_passport.json"
    pp.write_text(json.dumps(incomplete), encoding="utf-8")

    res = verify_admission_passport(pp, expected_preset="std", now=now)
    assert not res.valid
    assert any("passport_sha256" in e for e in res.errors)
    assert any("preset_results" in e for e in res.errors)


def test_passport_verify_rejects_tampered_sha_missing_expiry_and_failed_preset(tmp_path: Path) -> None:
    now = datetime.now(timezone.utc)

    # 1. Tampered passport_sha256
    tampered = _valid_passport_dict(now=now)
    tampered["verdict"] = "PASS"
    tampered["trial_count"] = 999  # modifies payload without recomputing sha
    p_tampered = tmp_path / "tampered.json"
    p_tampered.write_text(json.dumps(tampered), encoding="utf-8")
    res_t = verify_admission_passport(p_tampered, expected_preset="std", now=now)
    assert not res_t.valid
    assert any("passport_sha256" in e for e in res_t.errors)

    # 2. Missing expires_at
    no_exp = _valid_passport_dict(now=now)
    no_exp["expires_at"] = ""
    no_exp["passport_sha256"] = _compute_canonical_passport_sha(no_exp)
    p_no_exp = tmp_path / "no_exp.json"
    p_no_exp.write_text(json.dumps(no_exp), encoding="utf-8")
    res_e = verify_admission_passport(p_no_exp, expected_preset="std", now=now)
    assert not res_e.valid
    assert any("expires_at" in e for e in res_e.errors)

    # 3. preset_results[preset].passed is False
    bad_pr = _valid_passport_dict(now=now)
    bad_pr["preset_results"]["std"]["passed"] = False
    bad_pr["passport_sha256"] = _compute_canonical_passport_sha(bad_pr)
    p_bad_pr = tmp_path / "bad_pr.json"
    p_bad_pr.write_text(json.dumps(bad_pr), encoding="utf-8")
    res_p = verify_admission_passport(p_bad_pr, expected_preset="std", now=now)
    assert not res_p.valid
    assert any("passed" in e for e in res_p.errors)

    # 4. Non-empty reasons on PASS passport
    bad_reasons = _valid_passport_dict(now=now)
    bad_reasons["reasons"] = ["GATE_FAILED"]
    bad_reasons["passport_sha256"] = _compute_canonical_passport_sha(bad_reasons)
    p_bad_r = tmp_path / "bad_reasons.json"
    p_bad_r.write_text(json.dumps(bad_reasons), encoding="utf-8")
    res_r = verify_admission_passport(p_bad_r, expected_preset="std", now=now)
    assert not res_r.valid
    assert any("reasons" in e for e in res_r.errors)


def test_builder_handover_rejects_contradictory_and_expired_evidence(tmp_path: Path) -> None:
    """P0-3: builder_handover must reject missing passport_sha256, failed pure_alpha_gate, and expired passports."""
    sid = "bad_handover"
    pid = f"{sid}_std"
    now = datetime.now(timezone.utc)
    path = tmp_path / "docs" / "evidence" / "admissions" / f"{sid}.json"
    path.parent.mkdir(parents=True)

    base = {
        "schema_version": "1.0",
        "handover_schema": "builder_observation/1.0",
        "strategy_id": sid,
        "version": "1.0.0",
        "family_id": "demo",
        "preset": "std",
        "tranche_divisor": 1,
        "admission_status": "ADMITTED",
        "pit_contract_verified": True,
        "pure_alpha_gate": {"passed": True},
        "weights_sha256": "w" * 64,
        "logic_sha256": "a" * 64,
        "module_sha256": "m" * 64,
        "execution": {"entry_model": "next_vwap"},
        "signal_definition": {"hold_days": 1},
        "data": {"sources": [{"logical_name": "stock_daily"}]},
        "strategy_card": {
            "hold_days": 1,
            "execution_timing": "t_close_to_t1_vwap",
            "presets": [{"name": "std", "params": {"w": 0.05}}],
        },
        "upstream_passport": {
            "schema_version": "strategy_passport/1.0",
            "mode": "entrypoint",
            "verdict": "PASS",
            "passport_sha256": "p" * 64,
            "issued_at": (now - timedelta(hours=1)).isoformat(),
            "expires_at": (now + timedelta(days=30)).isoformat(),
        },
    }

    for invalid in (None, 20250229, "2025-02-29", "20250203"):
        bad_anchor = json.loads(json.dumps(base))
        bad_anchor["upstream_passport"]["history_start"] = invalid
        path.write_text(json.dumps(bad_anchor))
        profile = {"strategy_id": sid, "preset": "std", "evidence_sha256": sha256_file(path)}
        with pytest.raises(ValueError, match="history_start"):
            bridge._verified_card(path, profile)

    # Case A: pure_alpha_gate.passed is False despite ADMITTED
    case_a = json.loads(json.dumps(base))
    case_a["pure_alpha_gate"]["passed"] = False
    path.write_text(json.dumps(case_a), encoding="utf-8")
    prof_a = {
        "strategy_id": sid,
        "preset": "std",
        "evidence_sha256": sha256_file(path),
        "execution": {"default_entry": "next_vwap"},
        "strategies": [{"strategy_id": sid, "allocation": 0.0, "observe_when_zero": True}],
    }
    with pytest.raises(ValueError):
        bridge._verified_card(path, prof_a)

    # Case B: missing upstream_passport.passport_sha256
    case_b = json.loads(json.dumps(base))
    del case_b["upstream_passport"]["passport_sha256"]
    path.write_text(json.dumps(case_b), encoding="utf-8")
    prof_b = {**prof_a, "evidence_sha256": sha256_file(path)}
    with pytest.raises(ValueError):
        bridge._verified_card(path, prof_b)

    # Case C: expired passport must fail at discovery time (_verified_card / exported_specs)
    case_c = json.loads(json.dumps(base))
    case_c["upstream_passport"]["expires_at"] = (now - timedelta(days=1)).isoformat()
    path.write_text(json.dumps(case_c), encoding="utf-8")
    prof_c = {**prof_a, "evidence_sha256": sha256_file(path)}
    register_profile(pid, lambda root: prof_c, source="strategy-builder")
    try:
        with pytest.raises(ValueError):
            list(bridge.exported_specs(tmp_path))
    finally:
        unregister_profile(pid)


def test_card_loader_rejects_unknown_handover_schema() -> None:
    """P1-1: Unknown handover_schema must raise ValueError instead of passing through."""
    with pytest.raises(ValueError, match="handover_schema"):
        resolve_observation_card({"handover_schema": "builder_observation/9.9", "strategy_id": "x"})


def test_resolve_base_allocations_blocks_observation_handover_and_draft_evidence(tmp_path: Path) -> None:
    """P1-2: Observation-only builder handover or DRAFT_NOT_ADMITTED evidence cannot be allocated > 0."""
    spec = SimpleNamespace(strategy_id="obs_strat", version="1.0.0")
    item = SimpleNamespace(
        strategy_id="obs_strat",
        version="1.0.0",
        allocation=0.10,
        participates_in_portfolio=True,
        participation_role="ALLOCATED",
        enabled=True,
        run_state=None,
    )
    cfg = SimpleNamespace(sleeve_mode="portfolio", allocations=[item])

    obs_card = StrategyCard(
        strategy_id="obs_strat",
        version="1.0.0",
        path=tmp_path / "obs.json",
        raw={
            "strategy_id": "obs_strat",
            "version": "1.0.0",
            "handover_schema": "builder_observation/1.0",
            "admission_status": "ADMITTED",
            "risk_budget": {"max_portfolio_weight": 0.25},
        },
        sha256="0" * 64,
    )
    with pytest.raises(ValueError, match="observation"):
        resolve_base_allocations(cfg, [spec], [obs_card])

    draft_card = StrategyCard(
        strategy_id="obs_strat",
        version="1.0.0",
        path=tmp_path / "draft.json",
        raw={
            "strategy_id": "obs_strat",
            "version": "1.0.0",
            "admission_status": "DRAFT_NOT_ADMITTED",
            "pit_contract_verified": False,
            "risk_budget": {"max_portfolio_weight": 0.25},
        },
        sha256="0" * 64,
    )
    with pytest.raises(ValueError, match="ADMITTED"):
        resolve_base_allocations(cfg, [spec], [draft_card])


def test_cross_repo_se_sb_saa_end_to_end_contract(tmp_path: Path) -> None:
    """End-to-end SE -> SB -> SAA check (skipped if SE/SB are not importable)."""
    se_schema = pytest.importorskip("strategy_evaluation.passport.schema")
    sb_exporter = pytest.importorskip("strategy_builder.saa_exporter")
    sb_contract = pytest.importorskip("strategy_builder.contract")

    strat_src = (
        "import pandas as pd\n"
        "def build_weights(ctx):\n"
        "    return pd.DataFrame(columns=['date', 'symbol', 'weight'])\n"
    )
    strat_py = tmp_path / "e2e_demo.py"
    strat_py.write_text(strat_src, encoding="utf-8")
    card_yaml = tmp_path / "e2e_demo.yaml"
    card_yaml.write_text(
        "schema_version: strategy_card/1.0\n"
        "strategy_id: e2e_demo\n"
        "version: 1.0.0\n"
        "family_id: demo_family\n"
        "track: low_freq\n"
        "rebalance_type: periodic\n"
        "signal_origin: non_factor\n"
        "execution_timing: t_close_to_t1_vwap\n"
        "hold_days: 5\n"
        "required_data_feeds:\n"
        "  - daily_ohlcv\n"
        "presets:\n"
        "  - name: std\n"
        "    tranche_divisor: 1\n"
        "    params:\n"
        "      top_n: 10\n",
        encoding="utf-8",
    )
    card = sb_contract.load_strategy_card(card_yaml)
    logic_sha = sb_exporter.compute_logic_sha256_from_source(strat_src, card)
    now = datetime.now(timezone.utc)

    # 1. Incomplete passport (missing passport_sha256 & preset_results) must be rejected by ALL THREE
    bad_pp = _valid_passport_dict(strategy_id="e2e_demo", preset="std", logic_sha256=logic_sha, now=now)
    del bad_pp["passport_sha256"]
    del bad_pp["preset_results"]
    bad_pp_path = tmp_path / "bad_passport.json"
    bad_pp_path.write_text(json.dumps(bad_pp), encoding="utf-8")

    assert not se_schema.verify_strategy_passport(bad_pp_path, verify_weights=False, now=now).valid
    assert not verify_admission_passport(bad_pp_path, expected_preset="std", now=now).valid
    with pytest.raises(ValueError):
        sb_exporter.export_saa_package(
            strategy_path=strat_py,
            card_path=card_yaml,
            passport_path=bad_pp_path,
            output_dir=tmp_path / "out_bad",
            preset="std",
            now_utc=now,
        )

    # 2. Valid SE-canonical passport passes SE, SB export, and SAA verification
    good_pp = _valid_passport_dict(strategy_id="e2e_demo", preset="std", logic_sha256=logic_sha, now=now)
    weights = pd.DataFrame({"date": [20260105], "symbol": ["sh.600000"], "weight": [0.1]})
    weights.to_parquet(tmp_path / "weights.parquet", index=False)
    good_pp["preset_results"]["std"].update(
        weights_path="weights.parquet", weights_sha256=sb_contract.compute_weights_sha256(weights)
    )
    good_pp["passport_sha256"] = _compute_canonical_passport_sha(good_pp)
    good_pp_path = tmp_path / "good_passport.json"
    good_pp_path.write_text(json.dumps(good_pp), encoding="utf-8")

    assert se_schema.verify_strategy_passport(good_pp_path, verify_weights=True, now=now).valid
    assert verify_admission_passport(good_pp_path, expected_preset="std", now=now).valid

    # A valid outer digest cannot compensate for inconsistent preset evidence.
    for key, value in (
        ("weights_path", None), ("weights_sha256", "0" * 64),
        ("reasons", ["failed"]), ("nw_tstat", None), ("dsr", False),
        ("weights_path", "../weights.parquet"), ("returns_path", "absent.parquet"),
    ):
        invalid = json.loads(good_pp_path.read_text())
        entry = invalid["preset_results"]["std"]
        if key == "weights_path" and value is None:
            del entry[key]
        else:
            entry[key] = value
        invalid["passport_sha256"] = _compute_canonical_passport_sha(invalid)
        bad_pp_path.write_text(json.dumps(invalid))
        assert not se_schema.verify_strategy_passport(bad_pp_path, verify_weights=True, now=now).valid, key
        assert not verify_admission_passport(bad_pp_path, expected_preset="std", now=now).valid, key
        with pytest.raises(ValueError):
            sb_exporter.export_saa_package(
                strategy_path=strat_py, card_path=card_yaml, passport_path=bad_pp_path,
                output_dir=tmp_path / "out_invalid", preset="std", now_utc=now,
            )

    out_dir = tmp_path / "out_good"
    res = sb_exporter.export_saa_package(
        strategy_path=strat_py,
        card_path=card_yaml,
        passport_path=good_pp_path,
        output_dir=out_dir,
        preset="std",
        now_utc=now,
    )
    ev = json.loads(res.evidence_json_path.read_text(encoding="utf-8"))
    assert ev["admission_status"] == "ADMITTED"
    assert ev["pit_contract_verified"] is True
    assert ev["pure_alpha_gate"]["passed"] is True
    assert ev["upstream_passport"]["passport_sha256"] == good_pp["passport_sha256"]

    prof = {
        "strategy_id": "e2e_demo",
        "preset": "std",
        "evidence_sha256": sha256_file(res.evidence_json_path),
        "execution": {"default_entry": "next_vwap"},
        "strategies": [{"strategy_id": "e2e_demo", "allocation": 0.0, "observe_when_zero": True}],
    }
    verified = bridge._verified_card(res.evidence_json_path, prof)
    assert verified["admission"]["requested_role"] == "Window"
