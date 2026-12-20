from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from short_alpha_admission.execution.simulator import ExecutionConfig, apply_execution
from short_alpha_admission_extensions.config import ConfigCatalog
from short_alpha_admission_extensions.registry import build_registry
from short_alpha_admission_extensions.strategies.csi500_micro_brar_gate_30d import (
    STRATEGY_ID,
    build_csi500_micro_brar_gate_30d,
)
from tests.test_csi500_micro_brar_gate_30d import _SyntheticPITProvider

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CARDS_DIR = PROJECT_ROOT / "extensions/src/short_alpha_admission_extensions/resources/strategy_cards"


def _find_card_cap(card_dict: dict) -> float | None:
    if isinstance(card_dict, dict):
        if "max_portfolio_weight" in card_dict:
            return float(card_dict["max_portfolio_weight"])
        for val in card_dict.values():
            found = _find_card_cap(val)
            if found is not None:
                return found
    return None


def test_live_pure_equity_v0142_observes_micro_brar_without_altering_active_weights() -> None:
    cfg = ConfigCatalog.run_config("live_pure_equity_v0142", project_root=PROJECT_ROOT)
    registry = build_registry(PROJECT_ROOT)

    active = {a.strategy_id: a.allocation for a in cfg.allocations if a.enabled and a.allocation > 0}
    assert np.isclose(sum(active.values()), 0.90)
    assert active == {
        "csi300_low_beta_buf_v1": 0.25,
        "l3a_div_roe_trend_buf_v1": 0.25,
        "zz1800_div_lowto_capwt_30d_v1": 0.30,
        "sniper_panic_pcr_breadth_v1": 0.10,
    }

    obs = {a.strategy_id: a for a in cfg.allocations if a.enabled and a.allocation == 0.0}
    assert STRATEGY_ID in obs
    assert obs[STRATEGY_ID].observe_when_zero is True
    assert obs[STRATEGY_ID].family_id == "csi500_micro_brar_gate"

    for row in cfg.allocations:
        assert row.strategy_id in registry


def test_live_pure_equity_v0143_profile_card_caps_and_registry() -> None:
    assert "live_pure_equity_v0143" in ConfigCatalog.profile_ids()
    cfg = ConfigCatalog.run_config("live_pure_equity_v0143", project_root=PROJECT_ROOT)
    registry = build_registry(PROJECT_ROOT)

    assert cfg.capital_base_cny == 1_000_000
    assert np.isclose(cfg.portfolio_risk.max_total_weight, 0.90)

    active = {a.strategy_id: a.allocation for a in cfg.allocations if a.enabled and a.allocation > 0}
    assert np.isclose(sum(active.values()), 0.90)
    assert active == {
        "csi300_low_beta_buf_v1": 0.20,
        "l3a_div_roe_trend_buf_v1": 0.20,
        "zz1800_div_lowto_capwt_30d_v1": 0.20,
        "csi500_micro_brar_gate_30d_v1": 0.20,
        "sniper_panic_pcr_breadth_v1": 0.10,
    }

    obs_ids = {a.strategy_id for a in cfg.allocations if a.enabled and a.allocation == 0.0 and a.observe_when_zero}
    assert {
        "zz800_core4_sqrtcap_30d_v1",
        "csi500_ind_pv_val_20d_v1",
        "csi300_cash_earnings_yield_buf_v1",
    }.issubset(obs_ids)

    for sid, weight in active.items():
        assert sid in registry
        card = yaml.safe_load((CARDS_DIR / f"{sid}.yaml").read_text(encoding="utf-8"))
        cap = _find_card_cap(card)
        assert cap is not None and weight <= cap + 1e-9, f"{sid}: weight {weight} > cap {cap}"


def test_micro_brar_emits_tranche_divisor_1_and_passes_50w_100w_execution() -> None:
    provider = _SyntheticPITProvider(n_days=150, n_stocks=45)
    signals, _daily = build_csi500_micro_brar_gate_30d(
        "2025-05-01",
        "2025-08-01",
        data_provider=provider,
        top_n=20,
        exit_rank=40,
        rebalance_sessions=30,
    )
    assert not signals.empty
    assert "tranche_divisor" in signals.columns
    assert (signals["tranche_divisor"] == 1).all()

    # Scale signals to 20% sleeve allocation (v0.1.43 weight) and verify 50w & 100w execution has 0 LOT_TOO_SMALL
    first_dt = signals["signal_date"].min()
    one_day = signals[signals["signal_date"] == first_dt].copy()
    one_day["target_weight"] = one_day["target_weight"] * 0.20

    prices = provider.read("stock_daily").copy()
    prices = prices[pd.to_datetime(prices["trade_date"]) >= pd.Timestamp(first_dt)].copy()
    if "vwap" not in prices.columns:
        prices["vwap"] = (prices["open"] + prices["high"] + prices["low"] + prices["close"]) / 4.0
    if "is_st_static" not in prices.columns:
        prices["is_st_static"] = False

    for cap_cny in (500_000.0, 1_000_000.0):
        ex = apply_execution(
            one_day,
            prices,
            ExecutionConfig(
                capital_base_cny=cap_cny,
                entry_model="next_vwap",
                slippage_mode="none",
                apply_slippage=False,
            ),
        )
        assert not ex.empty
        assert (ex["reject_reason"] != "LOT_TOO_SMALL").all(), f"LOT_TOO_SMALL at {cap_cny}"
        assert ex["can_enter"].all()
