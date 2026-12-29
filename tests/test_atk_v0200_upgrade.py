from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from short_alpha_admission_extensions.config import ConfigCatalog
from short_alpha_admission_extensions.registry import build_registry
from short_alpha_admission_extensions.strategies.right_trend_quality_mom_20d import (
    STRATEGY_ID as RT_ID,
    build_right_trend_quality_mom_20d,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class _SyntheticProvider:
    def __init__(self, n_stocks: int = 40, n_days: int = 220) -> None:
        rng = np.random.default_rng(42)
        dates = pd.bdate_range("2025-01-02", periods=n_days)
        codes = [f"sz.{300001 + i:06d}" for i in range(n_stocks)]
        rows_px, rows_db, rows_ind = [], [], []
        industries = ["电子", "医药", "机械", "电力设备", "计算机", "汽车", "化工", "有色"]
        for i, code in enumerate(codes):
            drift = 0.0015 if i < 15 else -0.0003
            rets = rng.normal(drift, 0.015, n_days)
            px = 20.0 * np.cumprod(1.0 + rets)
            for t, d in enumerate(dates):
                rows_px.append({
                    "stock_code": code,
                    "trade_date": d,
                    "open": px[t] * 0.995,
                    "high": px[t] * 1.01,
                    "low": px[t] * 0.99,
                    "close": px[t],
                    "adj_factor": 1.0,
                    "volume": 5_000_000.0,
                    "amount_cny": 80_000_000.0,
                })
                rows_db.append({
                    "stock_code": code,
                    "trade_date": d,
                    "circ_mv_cny": 10e9 + i * 5e8,
                    "pe_ttm": 18.0 if i < 35 else -12.0,
                    "turnover_rate_f_pct": 2.0,
                })
                rows_ind.append({
                    "stock_code": code,
                    "trade_date": d,
                    "industry_l2": industries[i % len(industries)],
                })
        self._data = {
            "stock_daily": pd.DataFrame(rows_px),
            "daily_basic": pd.DataFrame(rows_db),
            "industry_pit": pd.DataFrame(rows_ind),
            **{f"universe_{pool}_pit": pd.DataFrame(
                [{"stock_code": c, "snapshot_date": d} for c in names for d in dates[::15]]
            ) for pool, names in [("csi300", codes[:20]), ("csi500", codes[20:])]},
        }

    def read(self, dataset_id: str, request=None) -> pd.DataFrame:
        df = self._data.get(dataset_id, pd.DataFrame()).copy()
        if df.empty or request is None or "trade_date" not in df.columns:
            return df
        if getattr(request, "start", None):
            df = df.loc[df["trade_date"] >= pd.Timestamp(request.start)]
        if getattr(request, "end", None):
            df = df.loc[df["trade_date"] <= pd.Timestamp(request.end)]
        return df.reset_index(drop=True)

    def known_at_for(self, dataset_id: str, trade_dates: pd.Series) -> pd.Series:
        del dataset_id
        return pd.to_datetime(trade_dates) + pd.Timedelta(hours=18)


def test_right_trend_quality_mom_20d_causal_and_tranche_divisor_one() -> None:
    provider = _SyntheticProvider()
    signals, daily = build_right_trend_quality_mom_20d(
        PROJECT_ROOT,
        start="2025-07-15",
        end="2025-11-05",
        data_provider=provider,
        top_n=20,
        exit_rank=35,
    )
    assert not signals.empty
    assert not daily.empty
    assert (signals["strategy_id"] == RT_ID).all()
    assert (signals["tranche_divisor"] == 1).all()
    # Loss-making stocks (i >= 35 -> sz.300036..300040) must be excluded by EP > 0 gate
    assert not signals["stock_code"].isin({f"sz.{300001 + i:06d}" for i in range(35, 40)}).any()
    assert float(signals["target_weight"].max()) <= 0.06 + 1e-6


def test_alpha_governor_cluster_v9_emits_tranche_divisor_one() -> None:
    src = (
        PROJECT_ROOT
        / "extensions/src/short_alpha_admission_extensions/strategies/alpha_governor_cluster_v9.py"
    ).read_text(encoding="utf-8")
    assert 'signals["tranche_divisor"] = 1' in src


def test_live_attack_v0200_cand_profile_card_caps_and_isolation() -> None:
    assert "live_attack_v0200_cand" in ConfigCatalog.profile_ids()
    cfg = ConfigCatalog.run_config("live_attack_v0200_cand", project_root=PROJECT_ROOT)
    registry = build_registry(PROJECT_ROOT)

    active = [s for s in cfg.allocations if float(s.allocation) > 0]
    assert len(active) == 6
    assert abs(sum(float(s.allocation) for s in active) - 0.90) < 1e-9

    defensive_anchors = {
        "csi300_low_beta_buf_v1",
        "zz1800_div_lowto_capwt_30d_v1",
        "l3a_div_roe_trend_buf_v1",
    }
    assert {s.strategy_id for s in active}.isdisjoint(defensive_anchors)
    for s in active:
        assert "etf" not in s.strategy_id.lower()
        spec = registry[s.strategy_id]
        card = yaml.safe_load(Path(spec.card_path).read_text(encoding="utf-8"))
        cap = float((card.get("risk_budget") or {}).get("max_portfolio_weight", 0.0))
        assert float(s.allocation) <= cap + 1e-9, f"{s.strategy_id}: {s.allocation} > cap {cap}"




def test_live_attack_v0201_profile_card_caps_and_isolation() -> None:
    assert "live_attack_v0201" in ConfigCatalog.profile_ids()
    cfg = ConfigCatalog.run_config("live_attack_v0201", project_root=PROJECT_ROOT)
    registry = build_registry(PROJECT_ROOT)

    active = [s for s in cfg.allocations if float(s.allocation) > 0]
    active_map = {s.strategy_id: float(s.allocation) for s in active}
    assert active_map == {
        "csi500_micro_brar_gate_30d_v1": 0.25,
        "right_trend_quality_mom_20d_v1": 0.20,
        "alpha_governor_cluster_v9": 0.20,
        "csi500_ind_pv_val_20d_v1": 0.15,
        "sniper_panic_pcr_breadth_v1": 0.10,
    }
    assert abs(sum(active_map.values()) - 0.90) < 1e-9

    # Redundant drags demoted to shadow (0.0)
    shadow_ids = {s.strategy_id for s in cfg.allocations if float(s.allocation) == 0.0}
    assert {"small_val_lowvol_rev_20d_v1", "structure_repair_buf_v1"}.issubset(shadow_ids)

    defensive_anchors = {
        "csi300_low_beta_buf_v1",
        "zz1800_div_lowto_capwt_30d_v1",
        "l3a_div_roe_trend_buf_v1",
    }
    assert set(active_map).isdisjoint(defensive_anchors)
    for sid, weight in active_map.items():
        assert "etf" not in sid.lower()
        spec = registry[sid]
        card = yaml.safe_load(Path(spec.card_path).read_text(encoding="utf-8"))
        cap = float((card.get("risk_budget") or {}).get("max_portfolio_weight", 0.0))
        assert weight <= cap + 1e-9, f"{sid}: {weight} > cap {cap}"


def test_registry_adapt_supports_rootless_builders() -> None:
    from tests.test_csi500_micro_brar_gate_30d import _SyntheticPITProvider

    registry = build_registry(PROJECT_ROOT)
    spec = registry["csi500_micro_brar_gate_30d_v1"]
    provider = _SyntheticPITProvider(n_stocks=24, n_days=190)
    # Must succeed via standard registry protocol: builder(root, start, end, data_provider=...)
    signals, daily = spec.builder(
        PROJECT_ROOT,
        "2025-08-01",
        "2025-11-15",
        data_provider=provider,
        top_n=10,
        exit_rank=16,
    )
    assert not signals.empty
    assert not daily.empty
    assert (signals["strategy_id"] == "csi500_micro_brar_gate_30d_v1").all()


def test_allocate_shared_event_cash_pool_no_leverage_and_idle_cash() -> None:
    from short_alpha_admission.paper.rebalance import allocate_shared_event_cash_pool

    # 0 active -> 100% idle cash
    r0 = allocate_shared_event_cash_pool([], pool_budget_weight=0.20, max_per_event_share=0.60)
    assert r0 == {"__idle_cash__": 0.20}

    # 1 active -> capped at 60% of pool (0.12) + 40% idle cash (0.08)
    r1 = allocate_shared_event_cash_pool(
        ["sniper_panic_pcr_breadth_v1"], pool_budget_weight=0.20, max_per_event_share=0.60
    )
    assert abs(r1["sniper_panic_pcr_breadth_v1"] - 0.12) < 1e-8
    assert abs(r1["__idle_cash__"] - 0.08) < 1e-8

    # 2 active -> scaled down proportionally so sum == 0.20 (never > 1.0x)
    r2 = allocate_shared_event_cash_pool(
        ["sniper_panic_pcr_breadth_v1", "idx_rebal_semiannual_v1"],
        pool_budget_weight=0.20,
        max_per_event_share=0.60,
    )
    assert abs(r2["sniper_panic_pcr_breadth_v1"] - 0.10) < 1e-8
    assert abs(r2["idx_rebal_semiannual_v1"] - 0.10) < 1e-8
    assert abs(r2["__idle_cash__"]) < 1e-8
    assert abs(sum(r2.values()) - 0.20) < 1e-8




def test_right_trend_spear_top8_10d_registered_and_runs() -> None:
    registry = build_registry(PROJECT_ROOT)
    assert "right_trend_spear_top8_10d_v1" in registry
    spec = registry["right_trend_spear_top8_10d_v1"]
    assert Path(spec.card_path).is_file()
    provider = _SyntheticProvider()
    signals, daily = spec.builder(PROJECT_ROOT, "2025-07-15", "2025-11-05", data_provider=provider)
    assert not signals.empty
    assert not daily.empty
    assert (signals["strategy_id"] == "right_trend_spear_top8_10d_v1").all()
    assert (signals["tranche_divisor"] == 1).all()
    assert int(signals.groupby("signal_date")["stock_code"].nunique().max()) <= 8
