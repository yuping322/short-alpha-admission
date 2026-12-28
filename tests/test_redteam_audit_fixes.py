"""Minimal reproduction unit tests for red-team audit fixes."""

from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.config.app import resolved_trade_date
from short_alpha_admission.config.runtime import PeriodSpec
from short_alpha_admission.data.health import _raw_refresh_health
from short_alpha_admission.execution.accounting import _bar_adjusted_return
from short_alpha_admission.execution.simulator import ExecutionConfig
from short_alpha_admission.paper.account import POSITION_COLUMNS, settle_account
from short_alpha_admission.paper.reconcile import paper_deviation_attribution
from short_alpha_admission_extensions.etf.overnight_c2_data import (
    _target_etf_quote,
    _validate_http_url,
)
from short_alpha_admission_extensions.intraday.auction_replay import (
    AuctionReplayConfig,
    run_auction_replay,
)


# ── 1. data/health.py: qdata & raw receipt fail-closed ──


def _make_qdata_provider(tmp_path: Path, dataset_id: str = "fina_indicator") -> SimpleNamespace:
    qroot = tmp_path / "qdata"
    qroot.mkdir(exist_ok=True)
    return SimpleNamespace(
        provider_id="qdata",
        data_root=tmp_path / "legacy_data",
        qdata_root=qroot,
        _qdata_datasets={dataset_id},
    )


@pytest.mark.parametrize(
    ("manifest_body", "expected_reason_prefix"),
    [
        (json.dumps({"tables": {}}), "fina_indicator_qdata_manifest_timestamp_missing"),
        (json.dumps({"generated_at": "NaT"}), "fina_indicator_qdata_manifest_invalid_timestamp"),
        (json.dumps({"generated_at": "2026-12-25T16:00:00+08:00", "status": "FAILED"}), "fina_indicator_qdata_manifest_incomplete"),
        (json.dumps(["not", "a", "dict"]), "fina_indicator_qdata_manifest_invalid"),
        ("{corrupt json", "fina_indicator_qdata_manifest_invalid"),
    ],
)
def test_qdata_manifest_fails_closed_on_missing_nan_or_corrupt_payload(
    tmp_path: Path,
    manifest_body: str,
    expected_reason_prefix: str,
) -> None:
    provider = _make_qdata_provider(tmp_path)
    (provider.qdata_root / "manifest.json").write_text(manifest_body, encoding="utf-8")
    res = _raw_refresh_health(provider, "fina_indicator", "2026-12-25")
    assert res == ("BLOCK", expected_reason_prefix)


@pytest.mark.parametrize(
    "receipt_body",
    [
        json.dumps(["not-a-dict"]),
        json.dumps({"observed_at": "NaT", "status": "PASS", "complete": True}),
        json.dumps({"observed_at": "", "status": "PASS", "complete": True}),
    ],
)
def test_raw_refresh_receipt_fails_closed_on_nat_or_non_dict(
    tmp_path: Path,
    receipt_body: str,
) -> None:
    tushare_dir = tmp_path / "data" / "tushare"
    tushare_dir.mkdir(parents=True)
    (tushare_dir / "fina_indicator_refresh_receipt.json").write_text(receipt_body, encoding="utf-8")
    provider = SimpleNamespace(provider_id="local_tushare", data_root=tmp_path / "data")
    res = _raw_refresh_health(provider, "fina_indicator", "2026-12-25")
    assert res == ("BLOCK", "fina_indicator_raw_refresh_receipt_missing_or_invalid")


# ── 2. execution/accounting.py: NaN truthiness guard ──


def test_bar_adjusted_return_rejects_nan_and_nonpositive_prev_close() -> None:
    assert math.isnan(_bar_adjusted_return(10.5, float("nan"), float("nan"), float("nan"), 5.0))
    assert math.isnan(_bar_adjusted_return(10.5, -10.0, 1.0, 1.0, 5.0))
    assert math.isnan(_bar_adjusted_return(10.5, 0.0, 1.0, 1.0, 5.0))


# ── 3. paper/account.py: zero-fill orders do not attribute slippage ──


def test_settle_account_zero_fill_rejected_order_records_zero_slippage_bps() -> None:
    today = "2026-03-02"
    prior = pd.DataFrame(columns=POSITION_COLUMNS)
    orders = pd.DataFrame([{
        "stock_code": "sz.000001",
        "signal_date": pd.Timestamp("2026-02-27"),
        "action": "BUY",
        "order_shares": 1000,
        "order_notional": 10_000.0,
        "reference_price": 10.0,
        "internal_shares": 0,
        "target_weight": 0.1,
    }])
    allocations = pd.DataFrame([{
        "strategy_id": "s1",
        "strategy_version": "v1",
        "stock_code": "sz.000001",
        "signal_date": pd.Timestamp("2026-02-27"),
        "feasible_portfolio_weight": 0.1,
        "hold_days": 5,
        "target_shares": 1000,
        "order_shares": 1000,
        "stop_loss_pct": None,
        "trailing_stop_pct": None,
    }])
    prices = pd.DataFrame([
        {
            "trade_date": pd.Timestamp("2026-02-27"),
            "stock_code": "sz.000001",
            "open": 10.0,
            "high": 10.0,
            "low": 10.0,
            "close": 10.0,
            "volume": 100_000.0,
            "amount": 1_000_000.0,
            "pct_change": 0.0,
        },
        {
            "trade_date": pd.Timestamp(today),
            "stock_code": "sz.000001",
            "open": 10.0,
            "high": 10.0,
            "low": 10.0,
            "close": 10.0,
            "volume": 0.0,  # suspended -> zero fill
            "amount": 0.0,
            "pct_change": 0.0,
        },
    ])
    calendar = pd.DataFrame([
        {"trade_date": pd.Timestamp("2026-02-27"), "is_open": 1},
        {"trade_date": pd.Timestamp(today), "is_open": 1},
        {"trade_date": pd.Timestamp("2026-03-03"), "is_open": 1},
    ])
    cfg = ExecutionConfig(fixed_slippage_bps=10.0, one_way_cost=0.001)
    _holdings, _strategy, fills, _summary = settle_account(
        orders=orders,
        allocations=allocations,
        prior=prior,
        prices=prices,
        calendar=calendar,
        config=cfg,
        date=today,
        cash=100_000.0,
    )
    assert not fills.empty
    row = fills.iloc[0]
    assert int(row["filled_shares"]) == 0
    assert row["execution_status"] == "REJECTED"
    assert float(row["slippage_bps"]) == 0.0


# ── 4. paper/reconcile.py: missing columns, NaT, and Inf safety ──


def test_paper_deviation_attribution_handles_missing_columns_nat_and_inf() -> None:
    empty_missing = paper_deviation_attribution(pd.DataFrame({"foo": [1, 2]}))
    assert empty_missing.empty

    pnl = pd.DataFrame([
        {
            "strategy_id": "s1",
            "trade_date": "not-a-date",
            "net_return": 0.01,
            "model_entry_price": 10.0,
            "paper_entry_price": 10.05,
        },
        {
            "strategy_id": "s1",
            "trade_date": "2026-03-02",
            "net_return": 0.02,
            "model_entry_price": float("inf"),
            "paper_entry_price": 10.05,
        },
    ])
    out = paper_deviation_attribution(pnl)
    assert len(out) == 1
    assert out.iloc[0]["trade_date"] == "2026-03-02"
    assert math.isfinite(float(out.iloc[0]["model_return"]))


# ── 5. config/app.py & config/runtime.py: strict date.fromisoformat ──


def test_strict_iso_date_parsing_rejects_trailing_garbage() -> None:
    assert resolved_trade_date("2026-03-02") == "2026-03-02"
    assert resolved_trade_date("2026-03-02T15:00:00") == "2026-03-02"
    with pytest.raises(ValueError):
        resolved_trade_date("2026-03-02;rm -rf /")
    with pytest.raises(ValueError):
        resolved_trade_date("2026-03-02INVALID")
    with pytest.raises(ValueError):
        PeriodSpec(
            research=("2021-01-01garbage", "2023-12-31"),
            validation=("2024-01-01", "2024-12-31"),
            lockbox=("2025-01-01", "2026-12-31"),
        )


# ── 6. auction_replay.py: NaN prices/volume do not crash or poison cash ──


def test_auction_replay_handles_nan_open_close_volume_and_1450_without_poisoning_cash() -> None:
    bars = pd.DataFrame([
        {"trade_date": "2026-02-27", "stock_code": "sz.000001", "open": 9.0, "high": 9.2, "low": 8.9, "close": 9.09, "volume": 1e6, "up_limit": 10.0, "down_limit": 8.2},
        {"trade_date": "2026-03-02", "stock_code": "sz.000001", "open": 9.5, "high": 10.0, "low": 9.4, "close": 10.0, "volume": 1e6, "up_limit": 10.0, "down_limit": 8.2},
        {"trade_date": "2026-03-03", "stock_code": "sz.000001", "open": 9.8, "high": 10.5, "low": 9.7, "close": 10.4, "volume": 1e6, "up_limit": 11.0, "down_limit": 9.0},
        {"trade_date": "2026-03-04", "stock_code": "sz.000001", "open": np.nan, "high": np.nan, "low": np.nan, "close": np.nan, "volume": 1e5, "up_limit": 11.44, "down_limit": 9.36},
        {"trade_date": "2026-03-05", "stock_code": "sz.000001", "open": 10.5, "high": 10.6, "low": 10.4, "close": 10.5, "volume": 1e6, "up_limit": 11.5, "down_limit": 9.4},
    ])
    auction_quotes = pd.DataFrame([
        {"trade_date": "2026-03-03", "stock_code": "sz.000001", "open_price": 9.8, "auction_volume": 50_000.0},
    ])
    checkpoints = pd.DataFrame([
        {"trade_date": "2026-03-04", "stock_code": "sz.000001", "px_0930": np.nan, "px_1125": np.nan, "px_1450": np.nan},
    ])
    cfg = AuctionReplayConfig(initial_cash_cny=100_000.0, slippage_bps=0.0)
    res = run_auction_replay(bars, auction_quotes, checkpoints, config=cfg)
    nav = res.daily_nav
    assert not nav.empty
    assert np.all(np.isfinite(nav["cash_cny"].to_numpy(dtype=float)))
    assert np.all(np.isfinite(nav["equity_cny"].to_numpy(dtype=float)))


# ── 7. overnight_c2_data.py: URL scheme validation & strict date ──


def test_overnight_c2_data_validates_url_scheme_and_iso_date() -> None:
    assert _validate_http_url("https://query1.finance.yahoo.com/v8/finance/chart/SPY").startswith("https://")
    for bad in ("file:///etc/passwd", "ftp://example.com/a", "javascript:alert(1)", "https://"):
        with pytest.raises(ValueError):
            _validate_http_url(bad)
    with pytest.raises(ValueError):
        _target_etf_quote("159915.SZ", "2026-03-02;bad", token=None)


# ── 8. run_daily_paper_ci.py: partial dir is not committed; committed session skips ETF refresh ──


def test_run_daily_paper_ci_checks_manifest_and_skips_etf_refresh_on_committed_session() -> None:
    script = Path("scripts/run_daily_paper_ci.py").read_text(encoding="utf-8")
    assert 'session_committed = (committed_session / "manifest.json").is_file()' in script
    assert "refresh=(not args.skip_refresh and not session_committed)" in script
    assert "if previous_receipts and not session_committed and not (release_path or approval_path):" in script


def test_raw_refresh_health_accepts_qdata_v2_committed_and_blocks_corrupt(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from short_alpha_admission.data.health import _raw_refresh_health

    qroot = tmp_path / "qdata"
    qroot.mkdir()
    manifest = qroot / "manifest.json"
    provider = SimpleNamespace(
        data_root=tmp_path / "data",
        qdata_root=qroot,
        qdata_manifest=manifest,
        provider_id="qdata",
        _qdata_datasets=("fina_indicator",),
    )
    manifest.write_text(
        '{"status": "COMMITTED", "created_at": "2026-12-27T08:00:00Z"}',
        encoding="utf-8",
    )
    status, reason = _raw_refresh_health(provider, "fina_indicator", "2026-12-27")
    assert status == "PASS"
    assert reason.startswith("fina_indicator_qdata_observed_at:")

    manifest.write_text("{corrupt", encoding="utf-8")
    assert _raw_refresh_health(provider, "fina_indicator", "2026-12-27")[0] == "BLOCK"

    manifest.write_text('{"status": "FAILED", "created_at": "2026-12-27T08:00:00Z"}', encoding="utf-8")
    assert _raw_refresh_health(provider, "fina_indicator", "2026-12-27") == (
        "BLOCK",
        "fina_indicator_qdata_manifest_incomplete",
    )

    manifest.write_text('{"status": "COMMITTED"}', encoding="utf-8")
    assert _raw_refresh_health(provider, "fina_indicator", "2026-12-27") == (
        "BLOCK",
        "fina_indicator_qdata_manifest_timestamp_missing",
    )

