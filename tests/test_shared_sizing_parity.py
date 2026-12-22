from __future__ import annotations

import pandas as pd
import pytest

from short_alpha_admission.execution.simulator import round_entry_shares
from short_alpha_admission.execution.sizing import (
    apply_dynamic_weight_caps,
    compute_commission_cny,
    is_slot_affordable,
    min_entry_lot,
    resolve_tranche_divisor,
    round_a_share_entry_shares,
    round_single_entry_shares,
)


def test_vectorized_and_scalar_sizing_parity_across_boards() -> None:
    codes = pd.Series(["sh.600519", "sz.000001", "sh.688001", "sh.689009", "bj.430047", "bj.830799"])
    raw = pd.Series([150.9, 99.9, 205.7, 199.9, 105.4, 99.5])

    vec_sim = round_entry_shares(raw, codes, lot_size=100)
    vec_shared = round_a_share_entry_shares(raw, codes, lot_size=100, star_lot_size=200)
    scalar = pd.Series([round_single_entry_shares(float(r), str(c)) for r, c in zip(raw, codes)], dtype=float)

    pd.testing.assert_series_equal(vec_sim, vec_shared, check_names=False)
    pd.testing.assert_series_equal(vec_shared, scalar, check_names=False)
    assert list(vec_shared) == [100.0, 0.0, 205.0, 0.0, 105.0, 0.0]


def test_affordability_and_min_lot_and_commission() -> None:
    assert min_entry_lot("sh.688111") == 200
    assert min_entry_lot("sz.000001") == 100
    assert min_entry_lot("bj.830799") == 100

    assert is_slot_affordable(price=50.0, slot_budget_cny=10_000.0, stock_code="sh.688111") is True
    assert is_slot_affordable(price=50.0, slot_budget_cny=9_999.0, stock_code="sh.688111") is False
    assert is_slot_affordable(price=50.0, slot_budget_cny=5_000.0, stock_code="bj.830799") is True

    assert compute_commission_cny(10_000.0, commission_bps=2.5, min_commission_cny=5.0) == pytest.approx(5.0)
    assert compute_commission_cny(100_000.0, commission_bps=2.5, min_commission_cny=5.0) == pytest.approx(25.0)


def test_quant_core_round_to_lot_matches_saa_on_mainboard_and_bse() -> None:
    pytest.importorskip("quant_core.market_rules.sizing")
    from quant_core.market_rules.sizing import round_to_lot

    for code, raw, lot in (
        ("sh.600519", 150.9, 100),
        ("sz.000001", 99.9, 100),
    ):
        saa = float(round_single_entry_shares(raw, code))
        qc = float(round_to_lot(raw, lot))
        assert saa == qc


def test_star_board_saa_allows_whole_shares_above_lot_quant_core_truncates_to_lots() -> None:
    pytest.importorskip("quant_core.market_rules.sizing")
    from quant_core.market_rules.sizing import round_to_lot

    raw, lot = 205.7, 200
    assert round_single_entry_shares(raw, "sh.688001") == 205
    assert float(round_to_lot(raw, lot)) == 200.0


def test_tranche_divisor_and_dynamic_caps() -> None:
    df = pd.DataFrame({"tranche_divisor": [1, None, 0], "hold_days": [30, 20, 10]})
    div = resolve_tranche_divisor(df)
    assert list(div) == [1.0, 20.0, 1.0]

    w = pd.Series([0.08, 0.08, 0.08, 0.08], index=["a", "b", "c", "d"])
    ind = pd.Series(["tech", "tech", "tech", "bank"], index=["a", "b", "c", "d"])
    capped = apply_dynamic_weight_caps(w, max_single_name_weight=0.06, industries=ind, max_industry_weight=0.15)
    assert capped.max() <= 0.06 + 1e-12
    assert capped.loc[["a", "b", "c"]].sum() == pytest.approx(0.15)
    assert capped.loc["d"] == pytest.approx(0.06)
