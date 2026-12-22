"""Unit, determinism, PIT causality, zero-dependency, and registry tests for Alpha-Governor v10.1 Hybrid in SAA."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission_extensions.registry import resolve_registry
from short_alpha_admission_extensions.strategies.alpha_governor_v101_hybrid import (
    DEFAULT_HYBRID_MODE,
    POOL_SPECIALIST_ALLOWLIST,
    STRATEGY_ID,
    build_alpha_governor_v101_hybrid,
    build_stage1_exclusion_mask,
    compute_defensive_core_score,
)
from tests.test_alpha_governor_cluster_v9 import _SyntheticProvider, _make_equity_datasets


def test_v101_zero_dependency_on_external_alpha_governor() -> None:
    src = (
        Path(__file__).resolve().parents[1]
        / "extensions/src/short_alpha_admission_extensions/strategies/alpha_governor_v101_hybrid.py"
    ).read_text(encoding="utf-8")
    assert "import alpha_governor" not in src
    assert "from alpha_governor" not in src


def test_v101_registered_with_valid_card() -> None:
    reg = {s.strategy_id: s for s in resolve_registry(Path(__file__).resolve().parents[1])}
    assert STRATEGY_ID in reg
    spec = reg[STRATEGY_ID]
    assert spec.strategy_id == STRATEGY_ID
    assert spec.default_weight == 0.0
    assert spec.hold_days == 20
    assert spec.card_path.exists()
    card_txt = spec.card_path.read_text(encoding="utf-8")
    assert f"strategy_id: {STRATEGY_ID}" in card_txt


def test_v101_stage1_exclusion_and_cap() -> None:
    u = [f"sh.{600000 + i:06d}" for i in range(40)]
    cdist = pd.Series(np.linspace(0.0, 1.0, 40), index=u)
    blown = pd.Series([3.0 if i < 2 else 0.0 for i in range(40)], index=u)
    lufreq = pd.Series([4.0 if i == 2 else 0.0 for i in range(40)], index=u)
    mask = build_stage1_exclusion_mask(u, cdist, blown, lufreq, drop_dist_pct=0.15, max_total_exclusion_pct=0.35)
    assert bool(mask.iloc[0]) and bool(mask.iloc[1]) and bool(mask.iloc[2])
    assert int(mask.sum()) <= int(np.floor(40 * 0.35))


def test_v101_determinism_and_tranche_divisor_one() -> None:
    ds = _make_equity_datasets(n_days=160, n_stocks=48)
    prov1 = _SyntheticProvider(ds)
    prov2 = _SyntheticProvider(ds)

    root = Path(__file__).resolve().parents[1]
    sig1, meta1 = build_alpha_governor_v101_hybrid(
        root, "2024-10-01", "2025-01-15", data_provider=prov1,
        top_n=20, hybrid_mode=DEFAULT_HYBRID_MODE, pool_archetype="ZZ800",
    )
    sig2, meta2 = build_alpha_governor_v101_hybrid(
        root, "2024-10-01", "2025-01-15", data_provider=prov2,
        top_n=20, hybrid_mode=DEFAULT_HYBRID_MODE, pool_archetype="ZZ800",
    )
    assert not sig1.empty
    assert (sig1["tranche_divisor"] == 1).all()
    pd.testing.assert_frame_equal(sig1.reset_index(drop=True), sig2.reset_index(drop=True))
    pd.testing.assert_frame_equal(meta1.reset_index(drop=True), meta2.reset_index(drop=True))

    # Weights sum to 1.0 per signal_date
    sums = sig1.groupby("signal_date")["target_weight"].sum()
    assert np.allclose(sums.to_numpy(dtype=float), 1.0, atol=1e-6)


def test_v101_strict_pit_no_future_leakage() -> None:
    ds_base = _make_equity_datasets(n_days=160, n_stocks=48)
    ds_mut = {k: v.copy() for k, v in ds_base.items()}
    cutoff = pd.Timestamp("2024-12-02")
    fut_mask = pd.to_datetime(ds_mut["stock_daily"]["trade_date"]) > cutoff
    ds_mut["stock_daily"].loc[fut_mask, "close"] *= 2.5
    ds_mut["stock_daily"].loc[fut_mask, "open"] *= 2.5

    root = Path(__file__).resolve().parents[1]
    sig_base, _ = build_alpha_governor_v101_hybrid(
        root, "2024-10-01", "2024-12-02", data_provider=_SyntheticProvider(ds_base), top_n=20,
    )
    sig_mut, _ = build_alpha_governor_v101_hybrid(
        root, "2024-10-01", "2024-12-02", data_provider=_SyntheticProvider(ds_mut), top_n=20,
    )
    assert not sig_base.empty
    pd.testing.assert_frame_equal(sig_base.reset_index(drop=True), sig_mut.reset_index(drop=True))


def test_v101_rejects_dynamic_vol_mode_and_checks_allowlist() -> None:
    assert "ZZ800" not in POOL_SPECIALIST_ALLOWLIST["parkinson_to_cc_vol_ratio_20d"]
    assert "FullA_Liquid" in POOL_SPECIALIST_ALLOWLIST["parkinson_to_cc_vol_ratio_20d"]
    ds = _make_equity_datasets(n_days=100, n_stocks=32)
    with pytest.raises(ValueError, match="Unsupported hybrid_mode"):
        build_alpha_governor_v101_hybrid(
            Path(__file__).resolve().parents[1], "2024-10-01", "2024-10-20",
            data_provider=_SyntheticProvider(ds),
            hybrid_mode="dynamic_vol_timing",
        )
    idx = pd.Index(["A", "B", "C", "D"])
    s = compute_defensive_core_score(
        pd.Series([-0.04, -0.03, -0.02, -0.01], index=idx),
        pd.Series([0.01, 0.02, 0.03, 0.04], index=idx),
        pd.Series([0.05, 0.08, 0.10, 0.12], index=idx),
    )
    assert float(s.min()) >= 0.0 and float(s.max()) <= 1.0 and s["D"] > s["A"]
