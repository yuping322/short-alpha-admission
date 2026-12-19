"""Tests for orthogonal Master 7+1 additions integrated into SAA:
  1. etf_us_overnight_panic_c2_v1 (C2 159915 1-day US overnight panic MR + 09:25 gap guard)
  2. idx_rebal_semiannual_v1 (Engine 8 semi-annual CSI 1000/300 index rebalance arb)
  3. Trend-Gated MA60 idle-cash park upgrade for panic_sniper & overnight_c2
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.etf.overnight_c2 import (
    STRATEGY_ID as C2_STRATEGY_ID,
    build_overnight_c2_targets,
    compute_overnight_c2_signals,
    select_trend_ma60_cash_park,
)
from short_alpha_admission.etf.panic_sniper import build_etf_panic_sniper_targets
from short_alpha_admission_extensions.registry import build_registry, resolve_registry
from short_alpha_admission_extensions.strategies.etf_us_overnight_panic_c2 import (
    build_etf_us_overnight_panic_c2,
)
from short_alpha_admission_extensions.strategies.idx_rebal_semiannual import (
    STRATEGY_ID as IDX_STRATEGY_ID,
    build_idx_rebal_semiannual,
    select_index_rebalance_candidates,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_registry_resolves_and_validates_all_cards_including_new_additions() -> None:
    specs = resolve_registry(REPO_ROOT)
    by_id = {s.strategy_id: s for s in specs}
    assert IDX_STRATEGY_ID in by_id
    assert C2_STRATEGY_ID in by_id
    assert by_id[IDX_STRATEGY_ID].hold_days == 10
    assert by_id[IDX_STRATEGY_ID].entry_model == "next_open"
    assert by_id[IDX_STRATEGY_ID].default_weight == 0.0
    assert by_id[C2_STRATEGY_ID].hold_days == 1
    assert by_id[C2_STRATEGY_ID].entry_model == "next_open"
    assert by_id[C2_STRATEGY_ID].default_weight == 0.0
    assert len(by_id) == len(build_registry(REPO_ROOT))


def test_overnight_c2_strict_causality_and_stale_fail_closed() -> None:
    cn_dates = pd.bdate_range("2025-01-06", periods=10)
    us_dates = pd.bdate_range("2025-01-02", periods=10)
    spy = pd.Series(100.0, index=us_dates)
    spy.loc[pd.Timestamp("2025-01-08"):] = 97.0
    vix = pd.Series(15.0, index=us_dates)

    sig = compute_overnight_c2_signals(cn_dates, spy, vix)
    assert not bool(sig.trigger_mask.at[pd.Timestamp("2025-01-08")])
    assert bool(sig.trigger_mask.at[pd.Timestamp("2025-01-09")])
    assert not bool(sig.trigger_mask.at[pd.Timestamp("2025-01-10")])

    stale_cn = pd.DatetimeIndex([pd.Timestamp("2025-02-10")])
    stale_sig = compute_overnight_c2_signals(stale_cn, spy, vix)
    assert not bool(stale_sig.trigger_mask.iloc[0])


def test_overnight_c2_open_gap_guard_blocks_limit_up_chase() -> None:
    dates = pd.bdate_range("2025-01-02", periods=70)
    closes = pd.DataFrame(
        {
            "159915.SZ": np.full(70, 2.0),
            "511260.SH": np.linspace(100.0, 105.0, 70),
            "511360.SH": np.linspace(100.0, 100.5, 70),
        },
        index=dates,
    )
    opens = closes.copy()
    opens.loc[dates[63], "159915.SZ"] = 2.40  # +20% post-holiday gap-up open (like 2024-10-08)
    spy = pd.Series(100.0, index=dates)
    vix = pd.Series(15.0, index=dates)
    vix.iloc[62] = 18.0  # +20% VIX spike

    targets, diag = build_overnight_c2_targets(closes, spy, vix, opens=opens, max_open_gap=0.01)
    assert targets.loc[targets["role"] == "offensive_overnight_c2"].empty
    assert bool(diag.loc[diag["effective_date"] == dates[63], "gap_blocked"].iloc[0])


def test_trend_ma60_cash_park_switches_between_511260_and_511360() -> None:
    dates = pd.bdate_range("2025-01-02", periods=80)
    bond10 = np.concatenate([np.linspace(100.0, 108.0, 65), np.linspace(107.0, 98.0, 15)])
    closes = pd.DataFrame(
        {"511260.SH": bond10, "511360.SH": np.linspace(100.0, 101.0, 80), "159915.SZ": 2.0},
        index=dates,
    )
    assert select_trend_ma60_cash_park(dates[62], closes) == "511260.SH"
    assert select_trend_ma60_cash_park(dates[-1], closes) == "511360.SH"


def test_panic_sniper_trend_ma60_cash_park_opt_in() -> None:
    dates = pd.bdate_range("2025-01-02", periods=75)
    bond10 = np.concatenate([np.linspace(100.0, 106.0, 65), np.linspace(105.0, 97.0, 10)])
    closes = pd.DataFrame(
        {
            "510300.SH": np.full(75, 4.0),
            "159915.SZ": np.full(75, 2.0),
            "511260.SH": bond10,
            "511360.SH": np.full(75, 101.0),
            "511010.SH": np.full(75, 140.0),
        },
        index=dates,
    )
    amounts = pd.DataFrame(2e8, index=dates, columns=closes.columns)
    volumes = pd.DataFrame(1e7, index=dates, columns=closes.columns)
    tgt_static, _ = build_etf_panic_sniper_targets(closes, volumes, amounts, cash_park_mode="static")
    tgt_ma60, _ = build_etf_panic_sniper_targets(closes, volumes, amounts, cash_park_mode="trend_ma60")

    assert tgt_static.loc[tgt_static["signal_date"] == dates[62], "security_code"].iloc[0] == "511010.SH"
    assert tgt_static.loc[tgt_static["signal_date"] == dates[-2], "security_code"].iloc[0] == "511010.SH"
    assert tgt_ma60.loc[tgt_ma60["signal_date"] == dates[62], "security_code"].iloc[0] == "511260.SH"
    assert tgt_ma60.loc[tgt_ma60["signal_date"] == dates[-2], "security_code"].iloc[0] == "511360.SH"


def test_c2_targets_and_extension_adapter_end_to_end() -> None:
    dates = pd.bdate_range("2025-01-02", periods=70)
    closes = pd.DataFrame(
        {
            "159915.SZ": np.linspace(2.0, 2.2, 70),
            "511260.SH": np.linspace(100.0, 105.0, 70),
            "511360.SH": np.linspace(100.0, 100.5, 70),
        },
        index=dates,
    )
    spy = pd.Series(100.0, index=dates)
    vix = pd.Series(15.0, index=dates)
    vix.iloc[62] = 18.0

    targets, _diag = build_overnight_c2_targets(closes, spy, vix, cash_park_mode="trend_ma60")
    off = targets.loc[targets["role"] == "offensive_overnight_c2"]
    assert len(off) == 1
    assert off.iloc[0]["security_code"] == "159915.SZ"
    assert pd.Timestamp(off.iloc[0]["effective_date"]) == dates[63]

    signals, _meta = build_etf_us_overnight_panic_c2(
        REPO_ROOT, "2025-01-02", "2025-04-30", data_provider=None, etf_closes=closes, spy_close=spy, vix_close=vix
    )
    assert len(signals) == 1
    assert signals.iloc[0]["strategy_id"] == C2_STRATEGY_ID
    assert signals.iloc[0]["stock_code"] == "159915.SZ"


def test_idx_rebal_semiannual_pit_selection_and_builder() -> None:
    rows = []
    for i in range(20):
        rows.append({
            "ann_date": "2025-05-30",
            "stock_code": f"002{i:03d}.SZ",
            "index_code": "000852",
            "adv20_cny": (10_000_000.0 if i == 0 else (50_000_000.0 + i * 10_000_000.0)),
            "pre20_ret": 0.05,
            "is_st": (i == 19),
        })
    for i, r20 in enumerate([-0.08, -0.04, -0.01, 0.05, 0.12, 0.20]):
        rows.append({
            "ann_date": "2025-05-30",
            "stock_code": f"600{i:03d}.SH",
            "index_code": "000300",
            "adv20_cny": 500_000_000.0,
            "pre20_ret": r20,
            "is_st": False,
        })
    ev_df = pd.DataFrame(rows)
    sel = select_index_rebalance_candidates(ev_df, csi1000_top_n=15, csi300_low_pre20_q=0.50)
    c1000_sel = sel.loc[sel["sleeve_tag"] == "csi1000_top_liq"]
    c300_sel = sel.loc[sel["sleeve_tag"] == "csi300_low_pre20"]
    assert len(c1000_sel) == 15
    assert "002000.SZ" not in set(c1000_sel["stock_code"])
    assert "002019.SZ" not in set(c1000_sel["stock_code"])
    assert set(c300_sel["stock_code"]) == {"600000.SH", "600001.SH", "600002.SH"}

    signals, _meta = build_idx_rebal_semiannual(
        REPO_ROOT, "2025-01-01", "2025-12-31", data_provider=None, events_df=ev_df
    )
    assert len(signals) == 18
    assert (signals["strategy_id"] == IDX_STRATEGY_ID).all()
    assert (signals["hold_days"] == 10).all()
