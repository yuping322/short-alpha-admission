"""Phase B bridge tests: cross-repo sizing parity, reference bundle export & passport verifier."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

from short_alpha_admission.config.passport_verify import compute_passport_sha256, verify_admission_passport
from short_alpha_admission.execution.sizing import (
    compute_commission_cny,
    round_single_entry_shares,
)
from short_alpha_admission.reporting.reference_bundle_export import export_live_reference_bundle

VECTORS_PATH = Path(__file__).parent / "fixtures" / "sizing_parity_vectors.json"
VECTORS = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))["vectors"]


def _to_saa_code(sym: str) -> str:
    code, exch = sym.split(".")
    return f"{exch.lower()}.{code}"


@pytest.mark.parametrize("vec", VECTORS, ids=[v["name"] for v in VECTORS])
def test_saa_sizing_matches_cross_repo_parity_vectors(vec: dict) -> None:
    cash = float(vec["cash"]) / max(1, int(vec["tranche_divisor"]))
    industries = vec.get("industries") or {}
    max_single = float(vec["max_single_stock_weight"])
    max_ind = float(vec["max_industry_weight"])
    tradable = vec.get("tradable_mask")

    clipped = {
        sym: min(max(0.0, float(w)), max_single)
        for sym, w in vec["target_weights"].items()
        if float(w) > 0.0
    }
    if industries and max_ind < 1.0:
        ind_sums: dict[str, float] = {}
        for sym, w in clipped.items():
            ind = industries.get(sym, "UNKNOWN")
            ind_sums[ind] = ind_sums.get(ind, 0.0) + w
        for sym, w in list(clipped.items()):
            ind = industries.get(sym, "UNKNOWN")
            if ind_sums[ind] > max_ind:
                clipped[sym] = w * (max_ind / ind_sums[ind])

    shares: dict[str, int] = {}
    rejections: dict[str, str] = {}
    for sym, w in clipped.items():
        if tradable is not None and not tradable.get(sym, True):
            rejections[sym] = "UNTRADABLE"
            continue
        px = float(vec["prices"].get(sym, 0.0))
        if px <= 0.0:
            rejections[sym] = "INVALID_PRICE"
            continue
        raw_sh = (cash * w) / px
        qty = round_single_entry_shares(raw_sh, _to_saa_code(sym))
        if qty <= 0:
            rejections[sym] = "LOT_TOO_SMALL"
        else:
            shares[sym] = qty

    assert shares == vec["expected_shares"]
    assert rejections == vec["expected_rejections"]


def test_saa_min_commission_matches_5_rmb_floor() -> None:
    assert compute_commission_cny(10000.0, commission_bps=2.5) == 5.0
    assert abs(compute_commission_cny(100000.0, commission_bps=2.5) - 25.0) < 1e-9


def test_reference_bundle_export_and_passport_verification(tmp_path: Path) -> None:
    dates = pd.bdate_range("2026-01-05", periods=5)
    live_df = pd.DataFrame({"date": dates, "live_pure_equity_v0142": [0.001] * 5})
    pit_5f = pd.DataFrame({"date": dates, "MKT": [0.001] * 5})
    out = export_live_reference_bundle(
        tmp_path / "bundle",
        live_engine_returns=live_df,
        pit_factors_5f=pit_5f,
        bundle_version="2026-12-20",
        generated_at="2026-12-21T10:00:00+00:00",
    )
    expected_files = {
        "live_engine_returns.parquet",
        "pit_factors_5f.parquet",
        "production_feeds_catalog.json",
        "bundle_meta.json",
    }
    assert {p.name for p in out.iterdir()} == expected_files
    meta = json.loads((out / "bundle_meta.json").read_text(encoding="utf-8"))
    assert meta["schema_version"] == "live_reference_bundle/1.0"
    assert meta["live_engines"] == ["live_pure_equity_v0142"]

    now = datetime.now(timezone.utc)
    pp_path = tmp_path / "good_passport.json"
    pd.DataFrame({"date": [20260105], "symbol": ["sh.600000"], "weight": [0.1]}).to_parquet(
        tmp_path / "weights.parquet", index=False
    )
    weights_sha = hashlib.sha256(b"2026-01-05|600000.SH|0.10000000\n").hexdigest()
    good_payload = {
        "schema_version": "strategy_passport/1.0",
        "mode": "entrypoint",
        "verdict": "PASS",
        "strategy_id": "demo_strat",
        "family_id": "demo_family",
        "track": "low_freq",
        "logic_sha256": "a" * 64,
        "approved_presets": ["compact_10"],
        "rejected_presets": {},
        "preset_results": {"compact_10": {"preset": "compact_10", "passed": True, "weights_sha256": weights_sha, "weights_path": "weights.parquet"}},
        "reasons": [],
        "issued_at": (now - timedelta(hours=1)).isoformat(),
        "expires_at": (now + timedelta(days=30)).isoformat(),
    }
    good_payload["passport_sha256"] = compute_passport_sha256(good_payload)
    pp_path.write_text(json.dumps(good_payload), encoding="utf-8")
    assert verify_admission_passport(pp_path, expected_preset="compact_10", now=now).valid
    assert not verify_admission_passport(pp_path, expected_preset="unapproved", now=now).valid

    # Check the evidence even in core-only CI, where the external SE/SB test is skipped.
    for field, value in (
        ("weights_path", None), ("weights_sha256", "0" * 64),
        ("reasons", ["failed"]), ("nw_tstat", None), ("pbo_cscv", True),
    ):
        invalid = json.loads(pp_path.read_text())
        invalid["preset_results"]["compact_10"][field] = value
        invalid["passport_sha256"] = compute_passport_sha256(invalid)
        bad_path = tmp_path / "bad_evidence.json"
        bad_path.write_text(json.dumps(invalid))
        rejected = verify_admission_passport(bad_path, now=now)
        assert not rejected.valid
        assert any(field in error for error in rejected.errors)
    (tmp_path / "weights.parquet").write_bytes(b"not parquet")
    assert not verify_admission_passport(pp_path, now=now).valid

    expired_path = tmp_path / "expired_passport.json"
    expired_path.write_text(
        json.dumps(
            {
                "schema_version": "strategy_passport/1.0",
                "mode": "entrypoint",
                "verdict": "PASS",
                "approved_presets": ["compact_10"],
                "expires_at": (now - timedelta(days=1)).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    exp_res = verify_admission_passport(expired_path, expected_preset="compact_10", now=now)
    assert not exp_res.valid
    assert any("expired" in e for e in exp_res.errors)

    bad_ts_path = tmp_path / "bad_ts_passport.json"
    bad_ts_path.write_text(
        json.dumps(
            {
                "schema_version": "strategy_passport/1.0",
                "mode": "entrypoint",
                "verdict": "PASS",
                "approved_presets": ["compact_10"],
                "expires_at": "not-a-timestamp",
            }
        ),
        encoding="utf-8",
    )
    bad_ts_res = verify_admission_passport(bad_ts_path, expected_preset="compact_10", now=now)
    assert not bad_ts_res.valid
    assert any("invalid expires_at" in e for e in bad_ts_res.errors)




def test_paper_cli_passport_fail_closed_blocks_invalid_and_missing(tmp_path: Path) -> None:
    from short_alpha_admission.commands import paper as paper_cmd

    bad_passport = tmp_path / "bad_passport.json"
    bad_passport.write_text(
        json.dumps(
            {
                "schema_version": "strategy_passport/1.0",
                "verdict": "REJECT",
                "mode": "entrypoint",
                "approved_presets": ["standard"],
            }
        ),
        encoding="utf-8",
    )
    assert paper_cmd.main(["--passport", str(bad_passport), "--plan"]) == 2
    assert paper_cmd.main(["--passport", str(tmp_path / "missing.json"), "--plan"]) == 2
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not valid json", encoding="utf-8")
    assert paper_cmd.main(["--passport", str(corrupt), "--plan"]) == 2


def test_passport_rejects_string_approved_presets_and_gates_daily_and_ci(tmp_path: Path) -> None:
    from short_alpha_admission.commands import daily as daily_cmd
    from scripts import run_daily_paper_ci

    str_presets = tmp_path / "str_presets.json"
    str_presets.write_text(
        json.dumps(
            {
                "schema_version": "strategy_passport/1.0",
                "verdict": "PASS",
                "mode": "entrypoint",
                "approved_presets": "standard",
            }
        ),
        encoding="utf-8",
    )
    res = verify_admission_passport(str_presets, expected_preset="s")
    assert not res.valid
    assert any("non-empty list" in e for e in res.errors)

    assert daily_cmd.main(["--passport", str(str_presets), "--plan"]) == 2
    assert run_daily_paper_ci.main(["--passport", str(str_presets), "--profile", "live_pure_equity_v0142", "--book", "live_pure_equity_v0142"]) == 2
