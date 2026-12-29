"""Regression tests for SAA-Attack audit P0/P1 fixes."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

from short_alpha_admission.market_data.contracts import DataRequest
from short_alpha_admission.paper.main import _signal_expectation
from short_alpha_admission_extensions.data_sources.qdata_provider import (
    QDataProvider,
    _prune_year_files,
)
from short_alpha_admission_extensions.strategies.high_attack_spear import (
    compute_spear_factor_panels,
)
from short_alpha_admission_extensions.strategies.jq_complement_common import (
    excluded_board,
    load_price_panel,
)


def test_signal_expectation_recognizes_periodic_20d() -> None:
    spec = SimpleNamespace(metadata={})
    card = SimpleNamespace(raw={"signal_definition": {"rebalance": "periodic_20d"}})
    assert _signal_expectation(spec, card) == "20d"
    card_dash = SimpleNamespace(raw={"signal_definition": {"rebalance": "every 20-day"}})
    assert _signal_expectation(spec, card_dash) == "20d"


def test_excluded_board_blocks_bse_920_prefix_and_suffix() -> None:
    codes = pd.Series(
        [
            "920273.BJ",
            "bj.920273",
            "688001.SH",
            "sh.688001",
            "830001.BJ",
            "430001.BJ",
            " 920001.bj ",
            "000001.SZ",
            "300001.SZ",
            "600001.SH",
        ]
    )
    mask = excluded_board(codes).tolist()
    assert mask == [True, True, True, True, True, True, True, False, False, False]


def test_load_price_panel_avoids_colliding_close_column() -> None:
    class _FakeProvider:
        def read(self, dataset: str, request: DataRequest) -> pd.DataFrame:
            if dataset == "stock_daily":
                return pd.DataFrame(
                    {
                        "trade_date": [pd.Timestamp("2026-01-05")],
                        "stock_code": ["sz.000001"],
                        "open": [10.0],
                        "high": [10.5],
                        "low": [9.8],
                        "close": [10.2],
                        "volume_shares": [1000.0],
                        "amount_cny": [10200.0],
                        "vwap": [10.2],
                    }
                )
            if dataset == "daily_basic":
                return pd.DataFrame(
                    {
                        "trade_date": [pd.Timestamp("2026-01-05")],
                        "stock_code": ["sz.000001"],
                        "pb": [1.5],
                        "circ_mv_cny": [1e9],
                        "turnover_rate_f_pct": [2.0],
                        "close": [999.0],
                    }
                )
            return pd.DataFrame()

    panel, _ = load_price_panel(
        _FakeProvider(),
        "2026-01-05",
        "2026-01-05",
        stock_codes=["sz.000001"],
        lookback_days=10,
        require_basics=True,
    )
    assert "close" in panel.columns
    assert "close_x" not in panel.columns
    assert "close_y" not in panel.columns
    assert float(panel.loc[0, "close"]) == 10.2


def test_prune_year_files_keeps_multi_year_range_file(tmp_path: Path) -> None:
    p_old = tmp_path / "repurchase_2015_2020.parquet"
    p_span = tmp_path / "repurchase_2015_2026.parquet"
    p_single = tmp_path / "repurchase_2026.parquet"
    kept = _prune_year_files([p_old, p_span, p_single], "2026-01-01", "2026-12-18")
    assert p_old not in kept
    assert p_span in kept
    assert p_single in kept


def test_qdata_provider_legacy_normalizations(tmp_path: Path) -> None:
    qroot = tmp_path / "qdata"
    (qroot / "market_data" / "event" / "repurchase").mkdir(parents=True)
    (qroot / "market_data" / "daily" / "stock_valuation").mkdir(parents=True)
    (qroot / "market_data" / "financial" / "fina_indicator").mkdir(parents=True)
    (qroot / "market_data" / "financial" / "financial_balance").mkdir(parents=True)
    (qroot / "market_data" / "financial" / "financial_income").mkdir(parents=True)
    (qroot / "market_data" / "daily" / "stk_limit_price").mkdir(parents=True)
    (qroot / "market_data" / "meta").mkdir(parents=True)

    # 1. Repurchase: multi-year file, announce_date alias, filter "停止", aggregate same-day duplicates
    pd.DataFrame(
        [
            {"symbol": "000001.SZ", "announce_date": "2026-03-02", "amount": 100.0, "status": "实施"},
            {"symbol": "000001.SZ", "announce_date": "2026-03-02", "amount": 50.0, "status": "完成"},
            {"symbol": "000002.SZ", "announce_date": "2026-03-02", "amount": 999.0, "status": "停止"},
        ]
    ).to_parquet(qroot / "market_data" / "event" / "repurchase" / "repurchase_2015_2026.parquet", index=False)

    # 2. stock_valuation -> daily_basic: pb_ratio, turnover_rate_f, circulating_market_cap (亿元), drop close
    pd.DataFrame(
        [
            {
                "symbol": "000001.SZ",
                "date": "2026-03-02",
                "pb_ratio": 1.2,
                "turnover_rate_f": 2.5,
                "circulating_market_cap": 120.0,
                "close": 11.1,
            }
        ]
    ).to_parquet(qroot / "market_data" / "daily" / "stock_valuation" / "2026.parquet", index=False)

    # 3. fina_indicator under market_data/financial/: roe -> roe_waa, ocf_to_or -> ocf_to_profit
    pd.DataFrame(
        [
            {
                "symbol": "000001.SZ",
                "report_date": "2025-12-31",
                "pub_date": "2026-03-02",
                "roe": 12.0,
                "ocf_to_or": 0.18,
                "netprofit_yoy": 25.0,
            }
        ]
    ).to_parquet(qroot / "market_data" / "financial" / "fina_indicator" / "2026.parquet", index=False)

    # 4. financial_balance & financial_income under market_data/financial/
    pd.DataFrame(
        [
            {
                "symbol": "000001.SZ",
                "report_date": "2025-12-31",
                "pub_date": "2026-03-02",
                "inventories": 100.0,
                "accounts_receiv": 50.0,
            }
        ]
    ).to_parquet(qroot / "market_data" / "financial" / "financial_balance" / "2026.parquet", index=False)
    pd.DataFrame(
        [
            {
                "symbol": "000001.SZ",
                "report_date": "2025-12-31",
                "pub_date": "2026-03-02",
                "revenue": 1000.0,
            }
        ]
    ).to_parquet(qroot / "market_data" / "financial" / "financial_income" / "2026.parquet", index=False)

    # 5. stk_limit_price -> stk_limit
    pd.DataFrame(
        [
            {
                "symbol": "000001.SZ",
                "date": "2026-03-02",
                "limit_up_price": 11.0,
                "limit_down_price": 9.0,
            }
        ]
    ).to_parquet(qroot / "market_data" / "daily" / "stk_limit_price" / "2026.parquet", index=False)

    # 6. stock_info -> stock_basic: dedup by latest fetch_date, derive is_st_static from name
    pd.DataFrame(
        [
            {"symbol": "000001.SZ", "name": "平安银行", "fetch_date": "2026-01-01"},
            {"symbol": "000001.SZ", "name": "*ST平安", "fetch_date": "2026-03-01"},
            {"symbol": "000002.SZ", "name": "万科A", "fetch_date": "2026-03-01"},
        ]
    ).to_parquet(qroot / "market_data" / "meta" / "stock_info.parquet", index=False)

    prov = QDataProvider(tmp_path / "data", qdata_root=qroot, fallback_to_local_tushare=False)
    req = DataRequest.build("2026-01-01", "2026-03-10")

    rep = prov.read("repurchase", req)
    assert len(rep) == 1
    assert rep.loc[0, "stock_code"] == "sz.000001"
    assert float(rep.loc[0, "repurchase_amount"]) == 150.0

    db = prov.read("daily_basic", req)
    assert len(db) == 1
    assert "close" not in db.columns
    assert float(db.loc[0, "pb"]) == 1.2
    assert float(db.loc[0, "turnover_rate_f_pct"]) == 2.5
    assert float(db.loc[0, "circ_mv_cny"]) == 120.0 * 1e8

    fi = prov.read("fina_indicator", req)
    assert len(fi) == 1
    assert float(fi.loc[0, "roe_waa"]) == 12.0
    assert float(fi.loc[0, "ocf_to_profit"]) == 0.18

    bal = prov.read("financial_balance", req)
    inc = prov.read("financial_income", req)
    assert len(bal) == 1 and float(bal.loc[0, "inventory"]) == 100.0
    assert len(inc) == 1 and float(inc.loc[0, "operating_revenue"]) == 1000.0

    lim = prov.read("stk_limit", req)
    assert float(lim.loc[0, "up_limit"]) == 11.0
    assert float(lim.loc[0, "down_limit"]) == 9.0

    sb = prov.read("stock_basic", DataRequest.build())
    assert len(sb) == 2
    st_map = dict(zip(sb["stock_code"], sb["is_st_static"]))
    assert st_map == {"sz.000001": True, "sz.000002": False}


def test_spear9_rejects_destocking_and_hfq_and_crowd_fallback() -> None:
    dates = pd.bdate_range("2025-01-02", periods=90)
    syms = [f"sh.{600000 + i:06d}" for i in range(12)]
    rows = []
    for idx, s in enumerate(syms):
        is_destocking = idx < 4
        for t, d in enumerate(dates):
            px_adj = 10.0 * (1.0 + 0.004 * t)
            af = 1.0 if t < 50 else 2.0
            # Simulate a 2-for-1 split: raw price halves while adj_factor doubles.
            raw_px = px_adj / af
            rows.append(
                {
                    "trade_date": d,
                    "stock_code": s,
                    "open": raw_px * 0.99,
                    "high": raw_px * 1.01,
                    "low": raw_px * 0.98,
                    "close": raw_px,
                    "adj_factor": af,
                    # Spike amount on stock 11 at the end to verify crowd_ok amount fallback.
                    "amount": 5e9 if (idx == 11 and t == len(dates) - 1) else 5e7,
                    # Keep equal circ_mv so all names stay inside mv_smallmid [0.05, 0.70].
                    "circ_mv": 5e9,
                    "q_sales_yoy": 30.0,
                    "d_np_yoy": 10.0,
                    "np_yoy": 25.0,
                    "inv_rev_yoy": -0.05 if is_destocking else 0.10,
                    "ar_rev_yoy": -0.02,
                    "ps_ttm": 2.0,
                    # Omit turnover_rate_f_pct completely to trigger amount/amount_60d fallback.
                }
            )
    daily = pd.DataFrame(rows)
    panels = compute_spear_factor_panels(daily)
    last_s9 = panels["spear9_score"].iloc[-1]
    last_s7 = panels["spear7_score"].iloc[-1]
    # Destocking stocks (inv_rev_yoy <= 0) must be excluded from Spear-9.
    for s in syms[:4]:
        assert pd.isna(last_s9[s])
    # Active restocking stocks must pass Spear-9.
    for s in syms[4:]:
        assert pd.notna(last_s9[s])
    # HFQ adj_factor prevented the 2-for-1 split from turning ret_60_s5 negative, so Spear-1 stays populated.
    last_s1 = panels["spear1_score"].iloc[-1]
    for s in syms[:11]:
        assert np.isfinite(last_s1[s])
        assert np.isfinite(last_s7[s])
    # Amount-spike crowding fallback must drop stock 11 (rank 1.0 > 0.95) on crowd_ok-gated scores.
    assert pd.isna(last_s1[syms[11]])
    assert pd.isna(last_s7[syms[11]])
