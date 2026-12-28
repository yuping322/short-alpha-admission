"""Round 4 red-team audit minimal regression tests (R4-01..R4-10)."""

from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.commands.paper import _session_exit_code
from short_alpha_admission.data.health import scan_unadjusted_price_jumps
from short_alpha_admission.execution.risk import attach_pit_style_metrics, validate_risk_budget
from short_alpha_admission.execution.sizing import apply_dynamic_weight_caps, compute_commission_cny
from short_alpha_admission.paper.book import release_manifest
from short_alpha_admission.paper.evidence import is_qualifying_forward_session, session_artifact_issues
from short_alpha_admission.paper.main import _ensure_state_from_session, _pending_state_from_session
from short_alpha_admission.paper.report import generate_paper_book_report
from short_alpha_admission.workflows.paper import _last_complete_date, book_status
from short_alpha_admission_extensions.etf.overnight_c2 import (
    CASH,
    compute_overnight_c2_signals,
    select_trend_ma60_cash_park,
)
from short_alpha_admission_extensions.policies.regime import (
    _classify_regime,
    activation_plan,
    market_snapshot,
)


def test_r4_01_overnight_c2_rejects_zero_or_inf_us_and_park_prices() -> None:
    """Zero/non-finite US closes must not trigger false inf panic buys; zero park ETF falls back."""
    cn_dates = pd.DatetimeIndex(["2026-01-05", "2026-01-06", "2026-01-07"])
    spy = pd.Series([500.0, 0.0, 501.0], index=pd.to_datetime(["2026-01-02", "2026-01-05", "2026-01-06"]))
    vix = pd.Series([15.0, 0.0, 15.1], index=pd.to_datetime(["2026-01-02", "2026-01-05", "2026-01-06"]))
    sig = compute_overnight_c2_signals(cn_dates, spy, vix)
    assert not bool(sig.trigger_mask.any())
    assert not np.isinf(sig.spy_ret1.dropna()).any()
    assert not np.isinf(sig.vix_ret1.dropna()).any()

    closes = pd.DataFrame(
        {"511260.SH": [0.0, 0.0], "511360.SH": [0.0, 0.0]},
        index=pd.to_datetime(["2026-01-05", "2026-01-06"]),
    )
    assert select_trend_ma60_cash_park(pd.Timestamp("2026-01-06"), closes) == CASH


def test_r4_02_regime_inf_and_nan_weight_multiplier_fail_closed() -> None:
    """Non-finite ret5 maps to UNKNOWN; NaN/inf weight_multiplier fails closed in activation_plan."""
    assert _classify_regime(float("inf"), 0.05, 0.0, True) == "UNKNOWN"
    assert _classify_regime(float("-inf"), 0.0, 0.05, True) == "UNKNOWN"

    dates = pd.date_range("2026-01-01", periods=6, freq="B")
    prices = pd.DataFrame(
        {
            "stock_code": ["sh.600000"] * 6,
            "trade_date": dates,
            "close": [0.0, 10.0, 10.0, 10.0, 10.0, 10.0],
        }
    )
    snap = market_snapshot(prices)
    assert snap["status"] == "UNKNOWN"

    decisions = pd.DataFrame([{"strategy_id": "s1", "review_decision": "Promote"}])
    policy = {
        "strategies": {
            "s1": {
                "current_production_eligible": True,
                "rules": {"RISK_ON_DIFFUSION": {"enabled": True, "weight_multiplier": float("nan")}},
            }
        }
    }
    plan = activation_plan({"trade_date": "2026-01-08", "status": "RISK_ON_DIFFUSION"}, decisions, policy)
    assert bool(plan.iloc[0]["enabled"]) is False
    assert float(plan.iloc[0]["weight_multiplier"]) == 0.0
    assert "invalid_weight_multiplier" in str(plan.iloc[0]["hard_blocks"])


def test_r4_03_risk_vol20_sanitizes_zero_close_and_flags_nan_weights() -> None:
    """Zero close in vol20 lookback must not yield inf; NaN holding weight must be flagged."""
    dates = pd.date_range("2026-01-01", periods=25, freq="B")
    closes = [10.0] * 25
    closes[2] = 0.0
    px = pd.DataFrame({"stock_code": ["sh.600000"] * 25, "trade_date": dates, "close": closes})

    class _FakeProvider:
        def read(self, dataset_id: str, req: object) -> pd.DataFrame:
            assert dataset_id == "stock_daily"
            return px

    frame = pd.DataFrame([{"stock_code": "sh.600000", "trade_date": dates[-1]}])
    enriched = attach_pit_style_metrics(frame, _FakeProvider(), [SimpleNamespace(metric="vol20")])
    v = enriched["vol20"].iloc[0]
    assert pd.isna(v) or math.isfinite(float(v))

    holdings = pd.DataFrame(
        [{"strategy_id": "s1", "stock_code": "sh.600000", "trade_date": "2026-01-10", "weight": float("nan")}]
    )
    spec = SimpleNamespace(
        strategy_id="s1",
        max_portfolio_weight=0.5,
        max_single_name_weight=0.1,
        max_industry_weight=None,
    )
    violations = validate_risk_budget(holdings, [spec])
    assert "s1" in violations
    assert any("non_finite_weight" in msg for msg in violations["s1"])


def test_r4_04_sizing_sanitizes_inf_weights_and_rejects_nan_commission_params() -> None:
    """+inf input weight must not produce NaN industry weights; NaN fee params must raise."""
    w = pd.Series([float("inf"), 0.10], index=["a", "b"])
    ind = pd.Series(["tech", "tech"], index=["a", "b"])
    capped = apply_dynamic_weight_caps(w, max_single_name_weight=None, industries=ind, max_industry_weight=0.20)
    assert bool(np.isfinite(capped).all())
    assert float(capped.loc["a"]) == 0.0
    assert float(capped.loc["b"]) == pytest.approx(0.10)

    with pytest.raises(ValueError, match="finite"):
        compute_commission_cny(10_000.0, commission_bps=float("nan"))


def test_r4_05_scan_unadjusted_price_jumps_ignores_zero_price_inf() -> None:
    """Corrupted zero close must not emit jump_return=inf."""
    px = pd.DataFrame(
        {
            "stock_code": ["sh.600000", "sh.600000"],
            "trade_date": ["2026-01-05", "2026-01-06"],
            "close": [0.0, 10.0],
        }
    )
    jumps = scan_unadjusted_price_jumps(px)
    assert jumps.empty or bool(np.isfinite(jumps["jump_return"].dropna()).all())


def test_r4_06_evidence_handles_non_dict_json_fail_closed(tmp_path: Path) -> None:
    """Non-dict JSON in manifest.json or regime_check_manifest.json fails closed without AttributeError."""
    session = tmp_path / "trade_date=2026-01-05"
    session.mkdir()
    (session / "manifest.json").write_text("[]", encoding="utf-8")
    assert is_qualifying_forward_session(session) is False

    (session / "regime_check_manifest.json").write_text("[]", encoding="utf-8")
    issues = session_artifact_issues(
        session,
        {"artifacts": {"regime_check_manifest.json": "0" * 64}},
        require_forward_context=True,
    )
    assert any(item.get("reason") == "invalid_regime_manifest" for item in issues)


def test_r4_07_paper_state_book_and_exit_code_handle_non_dict_json(tmp_path: Path) -> None:
    """Non-dict JSON in session manifest, state, release_manifest, or _session_exit_code never crashes."""
    session = tmp_path / "sessions" / "trade_date=2026-01-05"
    session.mkdir(parents=True)
    (session / "manifest.json").write_text("[]", encoding="utf-8")
    assert _session_exit_code(session) == 3

    pending = _pending_state_from_session(session)
    assert pending["last_trade_date"] == "2026-01-05"

    book = tmp_path / "book"
    book.mkdir()
    (book / "state.json").write_text("[]", encoding="utf-8")
    _ensure_state_from_session(book, session)
    repaired = json.loads((book / "state.json").read_text(encoding="utf-8"))
    assert isinstance(repaired, dict)
    assert repaired["last_trade_date"] == "2026-01-05"

    rel_root = tmp_path / "releases"
    rel_dir = rel_root / "trade_date=2026-01-05" / "config=abc"
    rel_dir.mkdir(parents=True)
    (rel_dir / "manifest.json").write_text("[]", encoding="utf-8")
    assert release_manifest(rel_root, "2026-01-05", "abc") == (None, None)


def test_r4_09_workflows_paper_and_report_handle_non_dict_json(tmp_path: Path) -> None:
    """Corrupt/non-dict book_config.json and session manifests fail closed cleanly."""
    book = tmp_path / "book_a"
    sess = book / "sessions" / "trade_date=2026-01-05"
    sess.mkdir(parents=True)
    (sess / "manifest.json").write_text("[]", encoding="utf-8")
    assert _last_complete_date(book) is None

    (book / "book_config.json").write_text("[]", encoding="utf-8")
    st = book_status(book)
    assert st["status"] == "INVALID_BOOK_CONFIG"

    (book / "manifest.json").write_text("[]", encoding="utf-8")
    out_html = generate_paper_book_report(book, run_id="test_r4")
    assert out_html.is_file()


def test_r4_08_orchestrator_non_dict_prior_manifest_does_not_crash(tmp_path: Path) -> None:
    """Non-dict prior manifest/receipts JSON in DailyRefresh must not raise AttributeError."""
    from short_alpha_admission.refresh.orchestrator import DailyRefresh

    class _DummySource:
        source_id = "dummy"
        def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
            raise RuntimeError("offline")

    out_root = tmp_path / "out"
    day_dir = out_root / "trade_date=2026-01-05"
    day_dir.mkdir(parents=True)
    (day_dir / "manifest.json").write_text("[]", encoding="utf-8")

    refresh = DailyRefresh(tmp_path, _DummySource(), output_root=out_root, data_root=tmp_path / "data")
    res = refresh.run("2026-01-05", datasets=("trade_calendar",), publish=False)
    assert res.status == "DATA_BLOCKED"


def test_r4_10_pit_st_disk_cache_uses_allow_nan_false_and_ci_non_dict_pointer(tmp_path: Path) -> None:
    """pit_st _write_disk_cache serializes with allow_nan=False; CI refresh_etf_snapshot handles non-dict pointer."""
    import importlib.util
    import inspect
    from short_alpha_admission_extensions.data_sources import pit_st

    src = inspect.getsource(pit_st._write_disk_cache)
    assert "allow_nan=False" in src

    spec = importlib.util.spec_from_file_location("run_daily_paper_ci", Path("scripts/run_daily_paper_ci.py"))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    etf_root = tmp_path / "etf"
    etf_root.mkdir()
    (etf_root / "latest.json").write_text("[]", encoding="utf-8")
    df, status, out_dir = mod.refresh_etf_snapshot(
        root=etf_root, trade_date="2026-01-05", token="", refresh=False
    )
    assert df.empty
    assert status.startswith("WARN:ETF_CACHE:")
    assert out_dir is None
