from __future__ import annotations

from pathlib import Path
import numpy as np
import pandas as pd

from short_alpha_admission.contracts.signals import validate_signals
from short_alpha_admission.plugins.configs import run_config
from short_alpha_admission.plugins.registry import resolve_registry

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class _SyntheticLowTurnoverProvider:
    """In-memory PIT provider for strict unit & causality tests."""

    def __init__(self, *, perturb_after: str | None = None) -> None:
        rng = np.random.default_rng(42)
        dates = pd.bdate_range("2025-01-02", periods=150)
        industries = ["银行", "医药生物", "机械设备", "汽车", "交通运输", "公用事业", "通信"]
        stock_rows = []
        basic_rows = []
        ind_rows = []
        for idx in range(42):
            code = "sh.688001" if idx == 41 else f"sh.{600000 + idx:06d}"
            ind = industries[idx % len(industries)]
            price = 10.0 + idx * 0.5
            for d_i, dt in enumerate(dates):
                ret = rng.normal(0.0005, 0.015 + 0.0005 * (idx % 5))
                if perturb_after is not None and dt > pd.Timestamp(perturb_after):
                    ret = 0.09 if idx % 2 == 0 else -0.09
                price = max(3.5, price * (1.0 + ret))
                stock_rows.append({
                    "stock_code": code,
                    "trade_date": dt,
                    "open": price * 0.998,
                    "high": price * 1.01,
                    "low": price * 0.99,
                    "close": price,
                    "volume_shares": 25_000_000.0,
                    "amount_cny": 250_000_000.0 + idx * 5_000_000.0,
                    "vwap": price,
                    "pct_change": ret * 100.0,
                })
                basic_rows.append({
                    "stock_code": code,
                    "trade_date": dt,
                    "circ_mv_cny": (2e9 + idx * 1e9),
                    "pe_ttm": 8.0 + (idx % 12) * 2.5,
                    "pb": 0.8 + (idx % 8) * 0.35,
                })
                if d_i == 0:
                    ind_rows.append({
                        "stock_code": code,
                        "trade_date": dt,
                        "industry_l2": ind,
                    })
        self._stock = pd.DataFrame(stock_rows)
        self._basic = pd.DataFrame(basic_rows)
        self._ind = pd.DataFrame(ind_rows)
        self._st = pd.DataFrame({
            "stock_code": ["sh.600000"] * len(dates),
            "trade_date": dates,
            "is_st_pit": [True] * len(dates),
        })
        self._bench = pd.DataFrame({
            "trade_date": dates,
            "close": np.linspace(6000.0, 6600.0, len(dates)),
            "daily_return": 0.0006,
        })

    def read(self, dataset_id: str, request):
        if dataset_id == "stock_daily":
            df = self._stock
        elif dataset_id == "daily_basic":
            df = self._basic
        elif dataset_id == "industry_pit":
            df = self._ind
        elif dataset_id == "benchmark_csi1000":
            df = self._bench
        elif dataset_id == "st_flags_pit":
            df = self._st
        else:
            raise KeyError(dataset_id)
        out = df.copy()
        if request.start:
            out = out[out["trade_date"] >= pd.Timestamp(request.start)]
        if request.end:
            out = out[out["trade_date"] <= pd.Timestamp(request.end)]
        return out.reset_index(drop=True)

    def known_at(self, _sources, dates: pd.Series) -> pd.Series:
        return pd.to_datetime(dates).dt.tz_localize("Asia/Shanghai") + pd.Timedelta(hours=16)


def test_low_turnover_core_strategies_registered_valid_and_industry_capped() -> None:
    sids = [
        "val_lowvol_liquid_20d_v1",
        "ind_neutral_val_lowvol_20d_v1",
        "small_val_lowvol_rev_20d_v1",
    ]
    specs = resolve_registry(PROJECT_ROOT, sids)
    assert [s.strategy_id for s in specs] == sids

    provider = _SyntheticLowTurnoverProvider()
    for spec in specs:
        sigs, daily = spec.builder(
            PROJECT_ROOT, "2025-06-01", "2025-07-15", data_provider=provider,
        )
        assert not sigs.empty
        assert not daily.empty
        validate_signals(sigs)
        assert (sigs["hold_days"] == 20).all()
        assert "sh.688001" not in set(sigs["stock_code"])
        assert "sh.600000" not in set(sigs["stock_code"])
        # Industry diversification check: every trade date spans multiple industries
        assert (daily["n_industries"] >= 5).all()


def test_low_turnover_core_is_strictly_causal_zero_lookahead() -> None:
    cutoff = "2025-07-01"
    base_provider = _SyntheticLowTurnoverProvider(perturb_after=None)
    future_shocked = _SyntheticLowTurnoverProvider(perturb_after=cutoff)
    for sid in [
        "val_lowvol_liquid_20d_v1",
        "ind_neutral_val_lowvol_20d_v1",
        "small_val_lowvol_rev_20d_v1",
    ]:
        spec = resolve_registry(PROJECT_ROOT, [sid])[0]
        s1, _ = spec.builder(PROJECT_ROOT, "2025-06-15", "2025-07-25", data_provider=base_provider)
        s2, _ = spec.builder(PROJECT_ROOT, "2025-06-15", "2025-07-25", data_provider=future_shocked)
        pre1 = s1[s1["signal_date"] <= pd.Timestamp(cutoff)].sort_values(["signal_date", "stock_code"]).reset_index(drop=True)
        pre2 = s2[s2["signal_date"] <= pd.Timestamp(cutoff)].sort_values(["signal_date", "stock_code"]).reset_index(drop=True)
        assert not pre1.empty
        pd.testing.assert_frame_equal(
            pre1[["signal_date", "stock_code", "target_weight", "score"]],
            pre2[["signal_date", "stock_code", "target_weight", "score"]],
        )


def test_live_low_turnover_v1_config_preset_contract() -> None:
    cfg = run_config("live_low_turnover_v1", project_root=PROJECT_ROOT)
    assert len(cfg.allocations) == 3
    assert sum(a.allocation for a in cfg.allocations) == 0.80
    assert cfg.portfolio_risk.max_total_weight == 0.80
    assert cfg.portfolio_risk.max_single_name_weight == 0.05
    assert cfg.portfolio_risk.max_industry_weight == 0.25
    assert cfg.primary.stop_loss_pct == 0.12
    assert cfg.primary.trailing_stop_pct == 0.15
