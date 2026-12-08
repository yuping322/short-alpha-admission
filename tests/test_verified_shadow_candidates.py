"""Regression tests for strictly verified SHADOW candidates:
- sniper_panic_pcr_breadth_v1
- csi500_ind_pv_val_20d_v1
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.data.health import source_health
from short_alpha_admission.market_data.contracts import canonical_dataset_id
from short_alpha_admission.plugins.configs import run_config
from short_alpha_admission_extensions.registry import resolve_registry
from short_alpha_admission.config.card_loader import load_card
from short_alpha_admission_extensions.strategies.csi500_ind_pv_val import (
    _score_csi500_day,
    _select_industry_neutral_targets,
    build_csi500_ind_pv_val_20d,
)
from short_alpha_admission_extensions.strategies.sniper_panic_pcr_breadth import (
    build_sniper_panic_pcr_breadth,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class _FakeShadowProvider:
    def __init__(self, datasets: dict[str, pd.DataFrame], universe_map: dict[str, pd.DataFrame]) -> None:
        self._datasets = datasets
        self._universe_map = universe_map

    def read(self, dataset_id: str, request=None) -> pd.DataFrame:
        canon = canonical_dataset_id(dataset_id)
        frame = self._datasets.get(canon, pd.DataFrame()).copy()
        if frame.empty or request is None:
            return frame
        if getattr(request, "stock_codes", None) and "stock_code" in frame.columns:
            frame = frame[frame["stock_code"].isin(set(request.stock_codes))].copy()
        return frame

    def universe(self, pool: str, as_of: str | None = None) -> list[str]:
        df = self._universe_map.get(pool, pd.DataFrame())
        return sorted(df["stock_code"].unique()) if not df.empty else []

    def universe_history(self, pool: str, start: str, end: str | None = None) -> pd.DataFrame:
        return self._universe_map.get(pool, pd.DataFrame()).copy()


def test_verified_shadow_strategies_registered_and_card_valid() -> None:
    specs = resolve_registry(
        PROJECT_ROOT,
        ["sniper_panic_pcr_breadth_v1", "csi500_ind_pv_val_20d_v1"],
    )
    assert [s.strategy_id for s in specs] == [
        "sniper_panic_pcr_breadth_v1",
        "csi500_ind_pv_val_20d_v1",
    ]
    cfg = run_config("live_low_turnover_v1", project_root=PROJECT_ROOT)
    by_id = {a.strategy_id: a for a in cfg.allocations}
    expected_weights = {
        "sniper_panic_pcr_breadth_v1": 0.07,
        "csi500_ind_pv_val_20d_v1": 0.05,
    }
    for sid, expected_w in expected_weights.items():
        assert sid in by_id
        assert by_id[sid].allocation == pytest.approx(expected_w)
        assert by_id[sid].enabled is True


def test_sniper_panic_pcr_breadth_sparse_safe_weighting_and_lagged_pcr() -> None:
    dates = pd.bdate_range("2025-01-02", periods=90)
    # Build 6 liquid profitable stocks where day 85 has severe breadth washout + PCR spike
    rows_p, rows_b, rows_f = [], [], []
    for idx, d in enumerate(dates):
        for s_i in range(6):
            code = f"sz.00000{s_i + 1}"
            base_px = 10.0 + 0.02 * idx + 0.01 * ((idx + s_i) % 3) * (s_i + 1)
            # On day 80..85, crash stocks with distinct drawdowns so ret5 <= -8% and std(ret5) > 0
            if 80 <= idx <= 85:
                px = base_px * (1.0 - (0.022 + 0.004 * s_i) * (idx - 79))
            else:
                px = base_px
            rows_p.append({
                "stock_code": code,
                "trade_date": d,
                "open": px,
                "high": px * 1.01,
                "low": px * 0.99,
                "close": px,
                "amount_cny": 120_000_000.0,
                "volume": 10_000_000.0,
                "down_limit": px * 0.88,
            })
            rows_b.append({
                "stock_code": code,
                "trade_date": d,
                "pe_ttm": 15.0 + s_i,
                "circ_mv_cny": 8e9,
            })
        if idx == 0:
            for s_i in range(6):
                rows_f.append({
                    "stock_code": f"sz.00000{s_i + 1}",
                    "pub_date": pd.Timestamp("2024-11-01"),
                    "stat_date": pd.Timestamp("2024-09-30"),
                    "roe": 12.0 + s_i,
                })

    bench = pd.DataFrame({
        "trade_date": dates,
        "close": [6000.0 * (0.93 if idx == 85 else 1.0) for idx in range(len(dates))],
    })
    pcr = pd.DataFrame({
        "trade_date": dates,
        "pcr_volume": [0.8 + 0.02 * (idx % 5) + (1.2 if idx == 85 else 0.0) for idx in range(len(dates))],
    })
    prov = _FakeShadowProvider(
        {
            "stock_daily": pd.DataFrame(rows_p),
            "daily_basic": pd.DataFrame(rows_b),
            "fina_indicator": pd.DataFrame(rows_f),
            "benchmark_csi1000": bench,
            "option_pcr": pcr,
        },
        {},
    )
    signals, _ = build_sniper_panic_pcr_breadth(
        PROJECT_ROOT,
        start=str(dates[80].date()),
        end=str(dates[-1].date()),
        top_n=40,
        hold_days=5,
        data_provider=prov,
    )
    assert not signals.empty
    # On sparse day (only 6 stocks triggered vs top_n=40), weights must NOT renormalize to 1/6;
    # each stock is capped at 1/top_n = 0.025 (leaving remainder cash).
    assert signals["target_weight"].max() <= 1.0 / 40.0 + 1e-9
    assert (signals["signal_date"] == dates[85]).any()


def test_csi500_ind_pv_val_rank_buffer_continuation_and_health() -> None:
    # Verify rank-buffer continuation keeps incumbents inside 2.5x without forced 40d dump
    scored = pd.DataFrame({
        "stock_code": [f"sh.60000{i}" for i in range(1, 11)],
        "industry_tag": ["电子"] * 10,
        "score": [10 - i for i in range(10)],
    })
    # sector_count=10 -> count=ceil(0.2*10)=2, exit_mult=2.5 -> buf_lim=5 (top 5 ranks kept!)
    picked = _select_industry_neutral_targets(
        scored,
        scored,
        held_codes={"sh.600004", "sh.600009"},  # #4 is inside top 5 buffer, #9 is outside!
        exit_mult=2.5,
    )
    assert set(picked["stock_code"]) == {"sh.600004", "sh.600001"}
    assert picked["target_weight"].sum() == pytest.approx(0.15)

    # Verify source_health passes universe_csi500_pit when >= 450 stocks are present
    csi500_snap = pd.DataFrame({
        "snapshot_date": [pd.Timestamp("2026-11-30")] * 500,
        "stock_code": [f"sh.{600000 + i}" for i in range(500)],
        "weight": [0.2] * 500,
    })
    csi1000_snap = pd.DataFrame({
        "snapshot_date": [pd.Timestamp("2026-11-30")] * 10,
        "stock_code": [f"sz.{1000 + i}" for i in range(10)],
        "weight": [0.1] * 10,
    })
    prov = _FakeShadowProvider(
        {
            "universe_csi500_pit": csi500_snap,
            "stock_daily": pd.DataFrame({"stock_code": ["sz.001000"], "trade_date": [pd.Timestamp("2026-12-04")], "close": [10.0]}),
            "daily_basic": pd.DataFrame({"stock_code": ["sz.001000"], "trade_date": [pd.Timestamp("2026-12-04")], "pe_ttm": [15.0]}),
            "industry_pit": pd.DataFrame({"stock_code": ["sz.001000"], "trade_date": [pd.Timestamp("2026-12-04")], "industry_l2": ["电子"]}),
        },
        {"csi1000": csi1000_snap, "csi500": csi500_snap},
    )
    card = load_card(
        PROJECT_ROOT
        / "extensions/src/short_alpha_admission_extensions/resources/strategy_cards/csi500_ind_pv_val_20d_v1.yaml"
    )
    health = source_health(prov, [card], "2026-12-04")
    c500_row = health.loc[health["dataset_id"] == "universe_csi500_pit"].iloc[0]
    assert c500_row["status"] == "PASS"
