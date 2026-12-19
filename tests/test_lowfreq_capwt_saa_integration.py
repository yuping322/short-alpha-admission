"""Integration & contract tests for SAA low-frequency CapWt/SqrtCap upgrade (v2)."""
from __future__ import annotations

from pathlib import Path
import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.contracts.signals import validate_signals
from short_alpha_admission_extensions.config import ConfigCatalog
from short_alpha_admission_extensions.registry import resolve_registry
from short_alpha_admission_extensions.strategies.csi300_buffered import (
    build_csi300_low_beta_buf,
)
from short_alpha_admission_extensions.strategies.lowfreq_capwt_core import (
    E1_ID,
    E4_ID,
    E5_ID,
    build_dyn_c2c3_midcore_sqrtcap_30d,
    build_zz1800_div_lowto_capwt_30d,
    build_zz800_core4_sqrtcap_30d,
)
from short_alpha_admission_extensions.strategies.strategy_utils import (
    assign_capped_weights,
    every_n_sessions_mask,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class _SyntheticLocalTushareProvider:
    """Deterministic provider matching exact SAA local_tushare contract columns."""

    def __init__(self, n_stocks: int = 80, n_days: int = 210, seed: int = 7) -> None:
        rng = np.random.default_rng(seed)
        dates = pd.bdate_range("2025-01-02", periods=n_days)
        codes = [f"sh.{600000 + i:06d}" for i in range(n_stocks)]
        industries = [f"Ind_{i % 8}" for i in range(n_stocks)]

        daily_rows = []
        basic_rows = []
        for idx, code in enumerate(codes):
            vol = 0.008 + 0.004 * (idx % 5)
            rets = rng.normal(0.0003, vol, size=n_days)
            prices = 10.0 * np.cumprod(1.0 + rets)
            mv = (1e9 + (idx + 1) ** 2 * 5e7) * (prices / 10.0)
            amt = 5e6 if idx < 5 else 8e7 + idx * 1e6
            turn_pct = 0.5 + 0.25 * (idx % 7) + rng.uniform(0.0, 0.3, size=n_days)
            dv = 0.5 + 0.6 * ((n_stocks - idx) / n_stocks) * 6.0
            pe = 8.0 + (idx % 20) * 1.5
            pb = 0.8 + (idx % 10) * 0.3
            for d, px, r, m, t in zip(dates, prices, rets, mv, turn_pct):
                daily_rows.append(
                    {
                        "trade_date": d,
                        "stock_code": code,
                        "open": px,
                        "high": px * 1.01,
                        "low": px * 0.99,
                        "close": px,
                        "pct_change": r * 100.0,
                        "amount_cny": amt,
                        "volume_shares": amt / px,
                        "vwap": px,
                    }
                )
                basic_rows.append(
                    {
                        "trade_date": d,
                        "stock_code": code,
                        "circ_mv_cny": m,
                        "total_mv_cny": m * 1.1,
                        "turnover_rate_f_pct": t,
                        "dv_ttm": dv,
                        "pe_ttm": pe,
                        "pb": pb,
                    }
                )
        self._daily = pd.DataFrame(daily_rows)
        self._basic = pd.DataFrame(basic_rows)
        self._codes = codes
        self._stock_basic = pd.DataFrame(
            {"stock_code": codes, "is_st_static": [i == 6 for i in range(n_stocks)]}
        )
        self._industry = pd.DataFrame(
            {"stock_code": codes, "trade_date": pd.Timestamp("2020-01-01"), "industry_l2": industries}
        )

    def read(self, dataset: str, request=None) -> pd.DataFrame:
        if dataset == "stock_daily":
            df = self._daily
        elif dataset == "daily_basic":
            df = self._basic
        elif dataset == "stock_basic":
            return self._stock_basic.copy()
        elif dataset == "industry_pit":
            return self._industry.copy()
        else:
            return pd.DataFrame()
        out = df.copy()
        if request is not None:
            if getattr(request, "start", None):
                out = out.loc[out["trade_date"] >= pd.Timestamp(request.start)]
            if getattr(request, "end", None):
                out = out.loc[out["trade_date"] <= pd.Timestamp(request.end)]
            if getattr(request, "stock_codes", None):
                out = out.loc[out["stock_code"].isin(set(request.stock_codes))]
        return out.reset_index(drop=True)

    def universe(self, pool: str, as_of: str | None = None) -> list[str]:
        del pool, as_of
        return list(self._codes)

    def source_fingerprint(self, datasets) -> str:
        return "synthetic_fp_v2"


def test_assign_capped_weights_enforces_stock_and_industry_caps() -> None:
    df = pd.DataFrame(
        {
            "stock_code": [f"s{i}" for i in range(30)],
            "circ_mv_cny": [1e11 if i < 6 else 1e9 for i in range(30)],
            "industry_l2": ["Bank" if i < 10 else f"Ind_{i % 6}" for i in range(30)],
        }
    )
    for mode in ("equal", "sqrt_circ_mv", "circ_mv"):
        w = assign_capped_weights(df, mode=mode, max_single_weight=0.06, max_industry_weight=0.20)
        assert np.isclose(w.sum(), 1.0, atol=1e-6)
        assert float(w.max()) <= 0.06 + 1e-9
        assert float(w.groupby(df["industry_l2"]).sum().max()) <= 0.20 + 1e-9


def test_assign_capped_weights_holds_cash_when_few_industries() -> None:
    df = pd.DataFrame(
        {
            "stock_code": [f"s{i}" for i in range(15)],
            "circ_mv_cny": np.linspace(1e9, 1e10, 15),
            "industry_l2": [f"Ind_{i % 3}" for i in range(15)],
        }
    )
    w = assign_capped_weights(df, mode="circ_mv", max_single_weight=0.06, max_industry_weight=0.20)
    assert float(w.sum()) <= 0.60 + 1e-6
    assert float(w.groupby(df["industry_l2"]).sum().max()) <= 0.20 + 1e-9


def test_every_n_sessions_mask_causal() -> None:
    dates = pd.Series(pd.bdate_range("2025-01-01", periods=65))
    assert list(np.flatnonzero(every_n_sessions_mask(dates, step=30).to_numpy())) == [0, 30, 60]


def test_registry_and_cards_validate_for_new_engines() -> None:
    specs = resolve_registry(PROJECT_ROOT, [E5_ID, E1_ID, E4_ID])
    assert [s.strategy_id for s in specs] == [E5_ID, E1_ID, E4_ID]
    assert all(s.hold_days == 30 and s.entry_model == "next_vwap" for s in specs)


def test_isolated_candidate_profile_and_v0140_unchanged() -> None:
    v0141 = ConfigCatalog.run_config("live_pure_equity_v0141_capwt_cand", project_root=PROJECT_ROOT)
    active = {a.strategy_id: a.allocation for a in v0141.allocations if a.allocation > 0}
    assert np.isclose(sum(active.values()), 0.90)
    assert set(active.keys()) == {
        E5_ID,
        "csi300_low_beta_buf_v1",
        "csi500_ind_pv_val_20d_v1",
        "structure_repair_buf_v1",
        "sniper_panic_pcr_breadth_v1",
    }
    assert v0141.portfolio_risk.max_industry_weight == pytest.approx(0.20)

    v0140 = ConfigCatalog.run_config("live_pure_equity_v0140", project_root=PROJECT_ROOT)
    v0140_active = {a.strategy_id: a.allocation for a in v0140.allocations if a.allocation > 0}
    assert E5_ID not in v0140_active
    assert v0140_active["csi300_low_beta_buf_v1"] == pytest.approx(0.25)
    assert v0140_active["csi300_cash_earnings_yield_buf_v1"] == pytest.approx(0.25)


@pytest.mark.parametrize(
    "builder,expected_id",
    [
        (build_zz800_core4_sqrtcap_30d, E5_ID),
        (build_zz1800_div_lowto_capwt_30d, E1_ID),
        (build_dyn_c2c3_midcore_sqrtcap_30d, E4_ID),
    ],
)
def test_new_strategies_end_to_end_local_tushare_contract(builder, expected_id: str) -> None:
    provider = _SyntheticLocalTushareProvider()
    signals, daily = builder(PROJECT_ROOT, "2025-07-01", "2025-10-20", data_provider=provider)
    assert not signals.empty and not daily.empty
    validate_signals(signals)
    assert set(signals["strategy_id"]) == {expected_id}
    # Confirm non-degenerate factor scores (proves turnover_rate_f_pct & dv_ttm were read!)
    assert signals["score"].nunique() > 10
    forbidden = {f"sh.{600000 + i:06d}" for i in (0, 1, 2, 3, 4, 6)}
    assert forbidden.isdisjoint(set(signals["stock_code"]))
    assert float(signals["target_weight"].max()) <= 0.06 + 1e-9
    assert float(signals.groupby("signal_date")["target_weight"].sum().max()) <= 1.0 + 1e-6


def test_csi300_buffered_opt_in_sqrtcap_weighting() -> None:
    provider = _SyntheticLocalTushareProvider(n_stocks=40, n_days=190, seed=11)
    sig_eq, _ = build_csi300_low_beta_buf(
        PROJECT_ROOT, "2025-07-01", "2025-09-20", data_provider=provider, weighting_mode="equal",
    )
    sig_sq, _ = build_csi300_low_beta_buf(
        PROJECT_ROOT, "2025-07-01", "2025-09-20", data_provider=provider, weighting_mode="sqrt_circ_mv",
    )
    assert not sig_eq.empty and not sig_sq.empty
    validate_signals(sig_eq)
    validate_signals(sig_sq)
    assert sig_eq.groupby("signal_date")["target_weight"].nunique().max() == 1
    assert sig_sq.groupby("signal_date")["target_weight"].nunique().max() > 1
    assert float(sig_sq["target_weight"].max()) <= 0.06 + 1e-9
