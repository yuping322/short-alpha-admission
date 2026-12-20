"""Unit tests for the decoupled small-capital execution adapter."""

from __future__ import annotations

import pandas as pd
import pytest

from short_alpha_admission.execution import (
    SmallCapConfig,
    adapt_small_cap_targets,
    build_small_cap_rebalance_plan,
)


def _sample_candidates() -> pd.DataFrame:
    rows = []
    # Mix of affordable/liquid stocks, an expensive stock (>50 CNY), and a low-ADV stock (<30M)
    for i in range(1, 21):
        code = f"sh.600{i:03d}"
        ind = f"IND_{i % 4}"
        rows.append({
            "stock_code": code,
            "score": float(100 - i),
            "price": 10.0 + (i % 5) * 5.0,
            "adv20_cny": 50_000_000.0,
            "industry": ind,
        })
    # High-priced stock (should be filtered out by max_price_cny=50.0)
    rows.append({
        "stock_code": "sh.600519",
        "score": 999.0,
        "price": 1500.0,
        "adv20_cny": 5_000_000_000.0,
        "industry": "IND_0",
    })
    # Low-liquidity stock (should be filtered out by min_adv_cny=30M)
    rows.append({
        "stock_code": "sz.000999",
        "score": 998.0,
        "price": 12.0,
        "adv20_cny": 10_000_000.0,
        "industry": "IND_1",
    })
    # STAR board stock (min 200 shares enforced by round_entry_shares)
    rows.append({
        "stock_code": "sh.688001",
        "score": 98.5,
        "price": 30.0,
        "adv20_cny": 80_000_000.0,
        "industry": "IND_2",
    })
    return pd.DataFrame(rows)


def test_adapt_small_cap_targets_filters_price_and_adv_and_caps_industry() -> None:
    cfg = SmallCapConfig(
        capital_cny=300_000.0,
        max_positions=8,
        max_price_cny=50.0,
        min_adv_cny=30_000_000.0,
        max_industry_weight=0.25,  # max 2 per industry out of 8
        buffer_multiplier=2.5,
    )
    targets = adapt_small_cap_targets(_sample_candidates(), cfg)

    assert len(targets) == 8
    assert "sh.600519" not in set(targets["stock_code"])
    assert "sz.000999" not in set(targets["stock_code"])
    star_mask = targets["stock_code"].str.fullmatch(r"sh\.68[89]\d{3}")
    assert targets.loc[~star_mask, "target_shares"].mod(100).eq(0).all()
    assert targets.loc[star_mask, "target_shares"].ge(200).all()
    assert targets["industry"].value_counts().max() <= 2
    assert targets["target_notional_cny"].sum() <= cfg.capital_cny + 1e-6


def test_buffer_retains_existing_holding_within_exit_rank() -> None:
    df = _sample_candidates()
    cfg = SmallCapConfig(
        capital_cny=300_000.0,
        max_positions=6,
        max_industry_weight=1.0,
        buffer_multiplier=2.5,  # exit_rank = 15
    )
    # sh.600012 ranks ~13th -> within exit_rank=15, should be retained!
    # sh.600020 ranks ~21st -> outside exit_rank=15, should be dropped!
    targets = adapt_small_cap_targets(df, cfg, current_holdings={"sh.600012": 1000, "sh.600020": 1000})

    codes = set(targets["stock_code"])
    assert "sh.600012" in codes
    assert "sh.600020" not in codes
    assert bool(targets.loc[targets["stock_code"] == "sh.600012", "retained_by_buffer"].iloc[0]) is True


def test_rebalance_plan_applies_no_trade_band_min_commission_and_cash_sweep() -> None:
    df = _sample_candidates()
    cfg_exempt = SmallCapConfig(
        capital_cny=120_000.0,
        max_positions=6,
        max_industry_weight=0.5,
        no_trade_band_pct=0.30,
        min_commission_cny=0.0,
        cash_sweep_symbol="511880.SH",
    )
    cfg_min5 = SmallCapConfig(
        capital_cny=120_000.0,
        max_positions=6,
        max_industry_weight=0.5,
        no_trade_band_pct=0.30,
        min_commission_cny=5.0,
        cash_sweep_symbol="511880.SH",
    )
    # First get target shares to simulate a tiny delta inside the 30% band
    base_targets = adapt_small_cap_targets(df, cfg_exempt)
    first = base_targets.iloc[0]
    slightly_off = max(100, int(first["target_shares"]) - 100)
    held = {str(first["stock_code"]): slightly_off}

    plan_exempt = build_small_cap_rebalance_plan(df, cfg_exempt, current_holdings=held)
    plan_min5 = build_small_cap_rebalance_plan(df, cfg_min5, current_holdings=held)

    assert plan_exempt["summary"]["skipped_no_trade_band"] >= 1
    assert plan_exempt["summary"]["estimated_total_fee_cny"] < plan_min5["summary"]["estimated_total_fee_cny"]
    assert plan_exempt["cash_sweep"]["active"] is True
    assert plan_exempt["cash_sweep"]["symbol"] == "511880.SH"
    assert plan_exempt["cash_sweep"]["amount_cny"] > 0.0


def test_small_cap_config_validation() -> None:
    with pytest.raises(ValueError, match="capital_cny"):
        SmallCapConfig(capital_cny=0.0)
    with pytest.raises(ValueError, match="buffer_multiplier"):
        SmallCapConfig(buffer_multiplier=0.5)
    with pytest.raises(ValueError, match="no_trade_band_pct"):
        SmallCapConfig(no_trade_band_pct=1.0)
