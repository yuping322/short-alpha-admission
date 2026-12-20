from __future__ import annotations

from pathlib import Path
import pandas as pd

from short_alpha_admission.execution.simulator import ExecutionConfig, apply_execution
from short_alpha_admission_extensions.strategies.lowfreq_capwt_core import _emit_weighted_signals


class _DummyProvider:
    def known_at(self, datasets, dates):
        return pd.to_datetime(dates) + pd.Timedelta(hours=20)


def test_lowfreq_emit_sets_tranche_divisor_from_rebalance_step():
    selected = pd.DataFrame(
        {
            "trade_date": pd.to_datetime(["2026-01-05", "2026-01-05"]),
            "stock_code": ["sh.600519", "sz.000001"],
            "score": [1.5, 1.0],
            "circ_mv_cny": [1e12, 2e11],
            "industry_l2": ["白酒", "银行"],
        }
    )
    sig_30, _ = _emit_weighted_signals(
        selected,
        provider=_DummyProvider(),
        strategy_id="zz800_core4_sqrtcap_30d_v1",
        datasets=["stock_daily"],
        beta_tag="zz800",
        alpha_tag="core4",
        weighting_mode="sqrt_circ_mv",
        max_single_weight=0.50,
        max_industry_weight=0.50,
        rebalance_step=30,
    )
    assert (sig_30["tranche_divisor"] == 1).all()

    sig_10, _ = _emit_weighted_signals(
        selected,
        provider=_DummyProvider(),
        strategy_id="zz800_core4_sqrtcap_30d_v1",
        datasets=["stock_daily"],
        beta_tag="zz800",
        alpha_tag="core4",
        weighting_mode="sqrt_circ_mv",
        max_single_weight=0.50,
        max_industry_weight=0.50,
        rebalance_step=10,
    )
    assert (sig_10["tranche_divisor"] == 3).all()


def test_tranche_divisor_prevents_high_price_lot_too_small():
    signals = pd.DataFrame(
        {
            "strategy_id": ["csi300_low_beta_buf_v1"],
            "strategy_version": ["v1"],
            "signal_date": pd.to_datetime(["2026-01-05"]),
            "stock_code": ["sh.600519"],
            "target_weight": [0.05],
            "hold_days": [20],
            "tranche_divisor": [1],
            "side": ["long"],
        }
    )
    prices = pd.DataFrame(
        {
            "stock_code": ["sh.600519", "sh.600519"],
            "trade_date": pd.to_datetime(["2026-01-05", "2026-01-06"]),
            "open": [1400.0, 1400.0],
            "high": [1410.0, 1410.0],
            "low": [1390.0, 1390.0],
            "close": [1400.0, 1400.0],
            "vwap": [1400.0, 1400.0],
            "volume": [2_000_000.0, 2_000_000.0],
            "amount_cny": [2.8e9, 2.8e9],
            "is_st_static": [False, False],
        }
    )
    cfg = ExecutionConfig(capital_base_cny=10_000_000.0, entry_model="next_vwap", slippage_mode="none", apply_slippage=False)
    ex_fixed = apply_execution(signals, prices, cfg)
    ex_buggy = apply_execution(signals.drop(columns=["tranche_divisor"]), prices, cfg)
    assert bool(ex_fixed["can_enter"].iloc[0]) is True
    assert float(ex_fixed["filled_weight"].iloc[0]) > 0.04
    assert bool(ex_buggy["can_enter"].iloc[0]) is False
    assert str(ex_buggy["reject_reason"].iloc[0]) == "LOT_TOO_SMALL"


def test_live_pure_equity_v0142_profile_and_card_caps():
    import numpy as np
    import yaml
    from short_alpha_admission_extensions.config import ConfigCatalog

    project_root = Path(__file__).resolve().parents[1]
    cfg = ConfigCatalog.run_config("live_pure_equity_v0142", project_root=project_root)
    assert cfg.capital_base_cny == 1_000_000
    active = {a.strategy_id: a.allocation for a in cfg.allocations if a.enabled and a.allocation > 0}
    assert np.isclose(sum(active.values()), 0.90)
    assert active == {
        "csi300_low_beta_buf_v1": 0.25,
        "l3a_div_roe_trend_buf_v1": 0.25,
        "zz1800_div_lowto_capwt_30d_v1": 0.30,
        "sniper_panic_pcr_breadth_v1": 0.10,
    }
    cards_dir = project_root / "extensions/src/short_alpha_admission_extensions/resources/strategy_cards"
    for sid, weight in active.items():
        card = yaml.safe_load((cards_dir / f"{sid}.yaml").read_text(encoding="utf-8"))
        # Locate max_portfolio_weight anywhere in card dict
        def _find_cap(obj):
            if isinstance(obj, dict):
                if "max_portfolio_weight" in obj:
                    return float(obj["max_portfolio_weight"])
                for v in obj.values():
                    res = _find_cap(v)
                    if res is not None:
                        return res
            return None
        cap = _find_cap(card)
        assert cap is not None and weight <= cap + 1e-9, f"{sid}: weight {weight} exceeds card cap {cap}"
