"""Regression tests for the 9-repo closeout audit fixes in short-alpha-admission."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.config.app import (
    _read_trade_calendar_frame,
    resolve_trade_calendar_path,
    resolved_trade_date,
)
from short_alpha_admission.contracts.portfolio_release import (
    build_strategy_budget_release,
    load_portfolio_release,
)
from short_alpha_admission.config.runtime import PortfolioRiskConfig
from short_alpha_admission.data.health import _PIT_ASOF_DATASETS
from short_alpha_admission.execution.accounting import _precompute_stock_sessions
from short_alpha_admission.execution.simulator import ExecutionConfig, _next_bar
from short_alpha_admission.infrastructure.files import sanitize_json_value
from short_alpha_admission.market_data.contracts import DataContractError, DataRequest
from short_alpha_admission.paper.account import POSITION_COLUMNS, plan_account, settle_account
from short_alpha_admission.workflows.daily import market_status
from short_alpha_admission.workflows.paper import _next_open_date
from short_alpha_admission_extensions.data_sources import QDataProvider


def test_qdata_trading_calendar_dir_and_is_trading_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    qdata_root = tmp_path / "qdata"
    cal_dir = qdata_root / "market_data" / "meta" / "trading_calendar"
    cal_dir.mkdir(parents=True)
    pd.DataFrame(
        {
            "date": ["2024-12-30", "2024-12-31"],
            "is_trading_day": [True, False],
        }
    ).to_parquet(cal_dir / "2024.parquet", index=False)
    pd.DataFrame(
        {
            "date": ["2025-01-02", "2025-01-03"],
            "is_trading_day": [True, True],
        }
    ).to_parquet(cal_dir / "2025.parquet", index=False)

    monkeypatch.setenv("QDATA_ROOT", str(qdata_root))
    resolved = resolve_trade_calendar_path(tmp_path / "data")
    assert resolved == cal_dir

    frame = _read_trade_calendar_frame(resolved)
    assert len(frame) == 4
    assert frame["is_open"].tolist() == [1, 0, 1, 1]

    assert market_status(tmp_path / "data", "2024-12-30") == "OPEN"
    assert market_status(tmp_path / "data", "2024-12-31") == "CLOSED"
    assert _next_open_date(tmp_path / "data", "2024-12-30", "2099-01-01") == "2025-01-02"
    assert resolved_trade_date(None, tmp_path / "data", strict=True) == "2025-01-03"


def test_qdata_provider_financial_pit_filtering_and_revision_dedup(tmp_path: Path) -> None:
    qdata_root = tmp_path / "qdata"
    bal_dir = qdata_root / "market_data" / "quarterly"
    bal_dir.mkdir(parents=True)
    pd.DataFrame(
        {
            "symbol": ["000001.SZ", "000001.SZ", "000001.SZ", "000001.SZ"],
            "report_date": ["2024-12-31", "2024-12-31", "2025-03-31", "2025-06-30"],
            "ann_date": ["2025-01-10", "2025-01-20", "2025-04-15", "2025-05-01"],  # last is pub < stat
            "inventories": [10.0, 12.0, 20.0, 30.0],
            "accounts_receiv": [5.0, 6.0, 8.0, 9.0],
        }
    ).to_parquet(bal_dir / "financial_balance.parquet", index=False)

    prov = QDataProvider(tmp_path / "data", qdata_root=qdata_root, fallback_to_local_tushare=False)
    df = prov.read("financial_balance", DataRequest.build("2025-01-01", "2025-03-31"))
    assert len(df) == 1
    assert df.loc[0, "stock_code"] == "sz.000001"
    assert df.loc[0, "inventory"] == 12.0
    assert df.loc[0, "accounts_receivable"] == 6.0
    assert pd.Timestamp(df.loc[0, "pub_date"]) == pd.Timestamp("2025-01-20")
    assert prov.source_files("financial_balance") == [bal_dir / "financial_balance.parquet"]


def test_qdata_provider_fails_closed_on_pk_corruption_and_marks_empty_no_rows(
    tmp_path: Path,
) -> None:
    qdata_root = tmp_path / "qdata"
    daily_dir = qdata_root / "market_data" / "daily" / "stock_daily"
    daily_dir.mkdir(parents=True)
    # Duplicate PK rows for 2025-01-02 / 000001.SZ
    pd.DataFrame(
        {
            "date": ["2025-01-02", "2025-01-02"],
            "symbol": ["000001.SZ", "000001.SZ"],
            "open": [10.0, 10.1],
            "high": [10.5, 10.6],
            "low": [9.8, 9.9],
            "close": [10.2, 10.3],
            "volume": [1000.0, 1100.0],
            "amount": [10200.0, 11300.0],
        }
    ).to_parquet(daily_dir / "2025.parquet", index=False)

    prov = QDataProvider(tmp_path / "data", qdata_root=qdata_root, fallback_to_local_tushare=True)
    with pytest.raises(DataContractError, match="duplicate rows"):
        prov.read("stock_daily", DataRequest.build("2025-01-01", "2025-01-10"))

    # Empty date window must record no_rows / BLOCK instead of PASS
    empty_df = prov.read("stock_daily", DataRequest.build("2026-01-01", "2026-01-10"))
    assert empty_df.empty
    last_record = prov._records[-1]
    assert "no_rows" in last_record.issues
    assert last_record.status == "BLOCK"


def test_health_registers_financial_statements_as_pit_asof() -> None:
    assert _PIT_ASOF_DATASETS["financial_balance"] == "pub_date"
    assert _PIT_ASOF_DATASETS["financial_income"] == "pub_date"


def test_sanitize_json_value_handles_numpy_scalars_and_1d_arrays() -> None:
    payload = {
        "inf32": np.float32(np.inf),
        "nan64": np.nan,
        "one_elem_nan": np.array([np.nan]),
        "series": pd.Series([1.0, float("inf"), float("nan")]),
        "ok": 2.5,
    }
    cleaned = sanitize_json_value(payload)
    dumped = json.dumps(cleaned, allow_nan=False)
    parsed = json.loads(dumped)
    assert parsed["inf32"] is None
    assert parsed["nan64"] is None
    assert parsed["one_elem_nan"] == [None]
    assert parsed["series"] == [1.0, None, None]
    assert parsed["ok"] == 2.5


def test_paper_account_never_produces_negative_buy_shares_on_negative_cash() -> None:
    """When cash is negative (-2,000), BUY must clamp buy_fill to 0 rather than executing negative shares."""
    buy_code = "sh.600000"
    held_code = "sz.000001"
    dates = pd.to_datetime(["2026-12-07", "2026-12-08"])
    prices = pd.DataFrame(
        [
            (buy_code, dates[0], 10.0, 10.0, 10.0, 1_000_000, 50_000_000.0, 11.0, 9.0, False, 0.0),
            (buy_code, dates[1], 10.0, 10.0, 10.0, 1_000_000, 50_000_000.0, 11.0, 9.0, False, 0.0),
            (held_code, dates[0], 10.0, 10.0, 10.0, 1_000_000, 50_000_000.0, 11.0, 9.0, False, 0.0),
            (held_code, dates[1], 10.0, 10.0, 10.0, 1_000_000, 50_000_000.0, 11.0, 9.0, False, 0.0),
        ],
        columns=[
            "stock_code",
            "trade_date",
            "open",
            "vwap",
            "close",
            "volume",
            "amount_cny",
            "up_limit",
            "down_limit",
            "is_st_static",
            "pct_change",
        ],
    )
    config = ExecutionConfig(
        capital_base_cny=10_000.0,
        min_amount_cny=0,
        one_way_cost=0.0003,
        fixed_slippage_bps=0.0,
        min_commission_cny=5.0,
    )
    prior_plan = pd.DataFrame(
        [
            {
                "lot_id": "lot_1",
                "stock_code": held_code,
                "strategy_id": "a",
                "strategy_version": "v1",
                "tranche_id": "t1",
                "signal_date": dates[0],
                "entry_date": dates[0],
                "hold_days": 5,
                "day_index": 0,
                "shares": 1_000,
                "mark_price": 10.0,
                "entry_price": 10.0,
                "cost_basis_cny": 10_000.0,
                "capital_base_cny": 10_000.0,
                "portfolio_weight": 0.5,
                "industry": "bank",
                "status": "OPEN",
                "exit_due": False,
                "exit_reason": "",
            }
        ]
    )
    prior = prior_plan.reindex(columns=POSITION_COLUMNS)
    target = pd.DataFrame([{"stock_code": buy_code, "industry": "bank", "feasible_weight": 0.5}])
    plan = plan_account(
        target,
        prior_plan,
        {buy_code: 10.0, held_code: 10.0},
        equity=8_000.0,
        signal_date="2026-12-07",
        entry_date=dates[1],
        block_b_share=True,
        block_star_board=False,
    )
    # With empty allocations: if buy_fill were negative (unclamped), line 402 would raise ValueError
    # ("account order has no strategy allocation"). Clamping buy_fill to 0 lets execution reach the
    # final fail-closed RuntimeError("negative cash or shares") guard instead.
    risk = PortfolioRiskConfig(max_total_weight=1.0, max_single_name_weight=1.0, max_industry_weight=1.0)
    with pytest.raises(RuntimeError, match="negative cash or shares"):
        settle_account(
            plan,
            pd.DataFrame(),
            prior,
            prices,
            prices[["trade_date"]],
            config,
            date="2026-12-08",
            cash=-2_000.0,
            risk=risk,
        )


def test_volume_shares_alias_in_simulator_and_accounting() -> None:
    prices = pd.DataFrame(
        {
            "stock_code": ["sz.000001", "sz.000001"],
            "trade_date": pd.to_datetime(["2025-01-02", "2025-01-03"]),
            "open": [10.0, 10.0],
            "close": [10.0, 10.0],
            "amount_cny": [1_000_000.0, 0.0],
            "volume_shares": [100_000.0, 0.0],
        }
    )
    nxt = _next_bar(prices)
    assert nxt.loc[0, "entry_volume"] == 0.0

    sessions = pd.DatetimeIndex(pd.to_datetime(["2025-01-02", "2025-01-03"]))
    aligned = _precompute_stock_sessions(
        prices, sessions, block_exit_limit_down=True, block_exit_suspended=True
    )
    assert "sz.000001" in aligned
    _raw_close, ok_long, _ok_short, _adj, _pct, exit_models = aligned["sz.000001"]
    assert bool(ok_long[0]) is True
    assert bool(ok_long[1]) is False
    raw_vwap, ok_long_vwap, _ok_short_vwap = exit_models["next_vwap"]
    assert float(raw_vwap[0]) == pytest.approx(10.0)
    assert bool(ok_long_vwap[1]) is False


def test_portfolio_release_rejects_nan_audit_total(tmp_path: Path) -> None:
    payload = build_strategy_budget_release(
        {"alpha": 0.5},
        valid_from="2026-12-07",
        valid_until="2027-03-31",
        policy_id="test_nan_audit",
    )
    payload["audit"]["total_allocation"] = math.nan
    rel_path = tmp_path / "release.json"
    rel_path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="audit total"):
        load_portfolio_release(rel_path)
