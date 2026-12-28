"""Minimal reproduction unit tests for Round 2 red-team audit fixes."""

from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from short_alpha_admission.data.catalog import verify_publish_time_assumption
from short_alpha_admission.execution.sizing import (
    compute_commission_cny,
    round_a_share_entry_shares,
    round_single_entry_shares,
)
from short_alpha_admission.execution.small_cap_adapter import (
    SmallCapConfig,
    _estimate_fee_cny,
    build_small_cap_rebalance_plan,
)
from short_alpha_admission.paper.evidence import UNCLASSIFIED, session_evidence_class
from short_alpha_admission.paper.main import _prior_small_cap_holdings
from short_alpha_admission.paper.monitoring import (
    BrinsonAttribution,
    DecayAlert,
    PoisonGuard,
    SlippageMonitor,
)
from short_alpha_admission.qdata_snapshot import publication
from short_alpha_admission_extensions.data_sources.refresh_normalize import normalize


# ── R2-01. qdata_snapshot.py: path traversal ("..") and non-dict manifest ──


def test_qdata_publication_rejects_dotdot_traversal_and_non_dict_manifest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("qdata", minversion="2.0")
    snap_dir = tmp_path / "snapshots"
    snap_dir.mkdir()
    monkeypatch.setenv("QDATA_SNAPSHOT_ID", "..")
    with pytest.raises(ValueError, match="Invalid qdata snapshot id"):
        publication(tmp_path)

    monkeypatch.setenv("QDATA_SNAPSHOT_ID", "snap_bad_list")
    (snap_dir / "snap_bad_list.json").write_text(json.dumps(["not-a-dict"]), encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid qdata publication"):
        publication(tmp_path)


# ── R2-02. execution/sizing.py: NaN commission, Inf shares, non-positive lot_size ──


def test_sizing_guards_nan_commission_inf_shares_and_bad_lot_size() -> None:
    assert compute_commission_cny(float("nan")) == 0.0
    assert compute_commission_cny(float("inf")) == 0.0
    assert compute_commission_cny(0.0) == 0.0

    rounded = round_a_share_entry_shares(
        pd.Series([float("inf"), float("-inf"), float("nan"), 250.0]),
        pd.Series(["sz.000001", "sz.000002", "sz.000003", "sz.000004"]),
    )
    assert rounded.tolist() == [0.0, 0.0, 0.0, 200.0]

    with pytest.raises(ValueError, match="lot_size"):
        round_single_entry_shares(100.0, "sz.000001", lot_size=0)
    with pytest.raises(ValueError, match="lot_size"):
        round_a_share_entry_shares(pd.Series([100.0]), pd.Series(["sz.000001"]), lot_size=0)


# ── R2-03. small_cap_adapter.py: NaN fee & Inf/None price_map ──


def test_small_cap_adapter_guards_nan_fee_and_inf_or_none_price_map() -> None:
    cfg = SmallCapConfig(capital_cny=300_000.0, min_commission_cny=5.0)
    assert _estimate_fee_cny(float("nan"), "BUY", cfg) == 0.0
    assert _estimate_fee_cny(float("inf"), "SELL", cfg) == 0.0

    candidates = pd.DataFrame([
        {"stock_code": "sz.000001", "score": 1.0, "price": 10.0, "adv20_cny": 5e7, "industry": "Tech"},
    ])
    plan = build_small_cap_rebalance_plan(
        candidates,
        cfg,
        price_map={"sz.000001": 10.0, "sz.000002": float("inf"), "sz.000003": None},  # type: ignore[dict-item]
    )
    assert math.isfinite(float(plan["summary"]["invested_cny"]))


# ── R2-04 & R2-05. refresh_normalize & local_tushare: negative volume VWAP ──


def test_refresh_normalize_masks_negative_and_zero_volume_vwap() -> None:
    raw = pd.DataFrame([
        {"ts_code": "000001.SZ", "trade_date": "20260302", "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.2, "vol": -100.0, "amount": 1000.0},
        {"ts_code": "000002.SZ", "trade_date": "20260302", "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.2, "vol": 0.0, "amount": 1000.0},
        {"ts_code": "000003.SZ", "trade_date": "20260302", "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.2, "vol": 100.0, "amount": 1020.0},
    ])
    norm = normalize("stock_daily", raw).set_index("stock_code")
    assert pd.isna(norm.loc["sz.000001", "vwap"])
    assert pd.isna(norm.loc["sz.000002", "vwap"])
    assert norm.loc["sz.000003", "vwap"] == pytest.approx(10.2)


# ── R2-06. paper/monitoring.py: missing columns & Inf guards ──


def test_monitoring_primitives_handle_missing_columns_and_inf() -> None:
    # Missing columns -> empty Series, no KeyError
    assert SlippageMonitor.compute_fill_slippage_bps(pd.DataFrame({"foo": [1]})).empty

    # Inf prices ignored rather than poisoning mean_bps
    fills = pd.DataFrame([
        {"strategy_id": "s1", "ref_price": 10.0, "paper_fill_price": float("inf"), "side": "buy"},
        {"strategy_id": "s1", "ref_price": 10.0, "paper_fill_price": 10.01, "side": "buy"},
    ])
    summary = SlippageMonitor(budget_bps=15.0).evaluate(fills)
    assert math.isfinite(float(summary.loc[summary["strategy_id"] == "s1", "mean_bps"].iloc[0]))

    # DecayAlert & PoisonGuard drop Inf before EWMA/mean
    ic = pd.Series([0.05] * 25 + [float("inf")])
    dec = DecayAlert(min_obs=20).evaluate(ic)
    assert math.isfinite(float(dec["ewma_ic"]))
    pg = PoisonGuard().evaluate(ic_series=ic, corr_series=pd.Series([0.2, float("inf")]), turnover_series=pd.Series([0.5, float("-inf")]))
    assert all(math.isfinite(v) for v in pg["metrics"].values())

    # BrinsonAttribution missing columns & Inf safety
    df_empty, totals_empty = BrinsonAttribution.decompose(pd.DataFrame({"foo": [1]}))
    assert df_empty.empty and totals_empty["total_active_return"] == 0.0
    _, totals_inf = BrinsonAttribution.decompose(pd.DataFrame([
        {"industry": "Tech", "portfolio_weight": 0.5, "benchmark_weight": 0.5, "portfolio_return": float("inf"), "benchmark_return": 0.01},
    ]))
    assert math.isfinite(totals_inf["total_active_return"])


# ── R2-07. paper/evidence.py: non-dict sidecar/manifest JSON ──


def test_session_evidence_class_handles_non_dict_json_gracefully(tmp_path: Path) -> None:
    session = tmp_path / "trade_date=2026-03-02"
    session.mkdir()
    (session / "manifest.json").write_text(json.dumps(["bad"]), encoding="utf-8")
    (session / "evidence_classification.json").write_text(json.dumps(["bad"]), encoding="utf-8")
    assert session_evidence_class(session) == UNCLASSIFIED


# ── R2-08. data/catalog.py: strict date_max parsing (no [:10] truncation) ──


def test_verify_publish_time_assumption_ignores_malformed_date_max_suffix() -> None:
    snap = SimpleNamespace(
        dataset_id="stock_daily",
        row_count=10,
        date_min="2026-01-01",
        date_max="2026-03-02;rm -rf /",
        actual_fetch_ts="2026-03-02T16:00:00+08:00",
    )
    res = verify_publish_time_assumption(snap)
    assert res["status"] == "verified"


# ── R2-09. scripts/run_daily_paper_ci.py: _fmt_bar NaN/Inf safety ──


def test_fmt_bar_handles_nan_and_inf_without_crashing() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("run_daily_paper_ci_mod", Path("scripts/run_daily_paper_ci.py"))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod._fmt_bar(float("nan"), 0.5) == ""
    assert mod._fmt_bar(0.2, float("inf")) == ""
    assert mod._fmt_bar(-0.1, 0.5) == ""
    assert mod._fmt_bar(0.5, 0.5, width=10) == "█" * 10


# ── R2-10. paper/main.py: _prior_small_cap_holdings filters Inf shares ──


def test_prior_small_cap_holdings_ignores_inf_target_shares(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import short_alpha_admission.paper.main as paper_main

    book = tmp_path / "book"
    session = book / "sessions" / "trade_date=2026-03-02"
    session.mkdir(parents=True)
    pd.DataFrame([
        {"stock_code": "sz.000001", "target_shares": float("inf")},
        {"stock_code": "sz.000002", "target_shares": 300.0},
    ]).to_parquet(session / "small_cap_targets.parquet", index=False)
    monkeypatch.setattr(paper_main, "_verified_committed_sessions", lambda _b: [session])
    holdings = _prior_small_cap_holdings(book, "2026-03-03")
    assert holdings == {"sz.000002": 300}

    # Also verify _verified_committed_sessions raises RuntimeError (not AttributeError) on non-dict manifest
    book2 = tmp_path / "book2"
    bad_sess = book2 / "sessions" / "trade_date=2026-03-02"
    bad_sess.mkdir(parents=True)
    (bad_sess / "manifest.json").write_text(json.dumps(["not-a-dict"]), encoding="utf-8")
    monkeypatch.undo()
    with pytest.raises(RuntimeError, match="manifest is invalid"):
        paper_main._verified_committed_sessions(book2)
