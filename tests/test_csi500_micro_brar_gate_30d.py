"""Comprehensive tests for csi500_micro_brar_gate_30d_v1 (causality, determinism, pre-gate, caps, contract)."""

from __future__ import annotations

from pathlib import Path
import numpy as np
import pandas as pd

from short_alpha_admission.plugins.configs import run_config
from short_alpha_admission.plugins.registry import build_registry, resolve_registry
from short_alpha_admission_extensions.strategies.csi500_micro_brar_gate_30d import (
    STRATEGY_ID,
    build_csi500_micro_brar_gate_30d,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class _SyntheticPITProvider:
    """Minimal strictly-causal in-memory MarketDataProvider for unit & causality tests."""

    def __init__(
        self,
        *,
        n_days: int = 160,
        n_stocks: int = 45,
        cutoff_idx: int | None = None,
        with_moneyflow: bool = True,
        with_lhb: bool = True,
        inject_landmine_stock: str | None = None,
    ) -> None:
        rng = np.random.default_rng(20261219)
        all_dates = pd.bdate_range("2025-01-02", periods=n_days)
        if cutoff_idx is not None:
            all_dates = all_dates[:cutoff_idx]
        self.dates = all_dates
        self.codes = [f"sh.{600001 + i}" for i in range(n_stocks)]
        industries = [f"SW_{i % 8}" for i in range(n_stocks)]
        self.ind_map = dict(zip(self.codes, industries))

        rows_px, rows_db, rows_mf, rows_lhb, rows_ind = [], [], [], [], []
        for idx_s, code in enumerate(self.codes):
            px = 10.0 + (idx_s % 10) * 1.5
            mv = (4.0e9 + idx_s * 3.0e8)
            for idx_d, dt in enumerate(all_dates):
                r = float(rng.normal(0.0005, 0.02))
                if inject_landmine_stock and code == inject_landmine_stock and idx_d >= 90:
                    r = 0.10  # repeated limit-ups
                pre_c = px
                op = px * (1.0 + float(rng.normal(0.0, 0.004)))
                cl = px * (1.0 + r)
                hi = max(op, cl) * (1.0 + abs(float(rng.normal(0.005, 0.004))))
                lo = min(op, cl) * (1.0 - abs(float(rng.normal(0.005, 0.004))))
                amt = 8.0e7 + (idx_s % 5) * 1.5e7
                turn = max(0.3, 1.5 + float(rng.normal(0.0, 0.3 + 0.02 * (idx_s % 7))))
                mf_net = float(rng.normal((idx_s - n_stocks / 2) * 2.0e5, 3.0e6))
                rows_px.append({
                    "stock_code": code,
                    "trade_date": dt,
                    "open": op,
                    "high": hi,
                    "low": lo,
                    "close": cl,
                    "pre_close": pre_c,
                    "pct_change": r * 100.0,
                    "volume": amt / max(cl, 1.0),
                    "amount_cny": amt,
                })
                rows_db.append({
                    "stock_code": code,
                    "trade_date": dt,
                    "turnover_rate_f_pct": turn,
                    "circ_mv_cny": mv,
                    "pe_ttm": 20.0,
                    "pb": 2.0,
                })
                if with_moneyflow:
                    rows_mf.append({
                        "stock_code": code,
                        "trade_date": dt,
                        "net_mf_amount_cny": mf_net,
                    })
                if with_lhb and (idx_d % 7 == 0 and idx_s < 8):
                    lhb_val = 5.0e8 if (inject_landmine_stock and code == inject_landmine_stock) else 2.0e7
                    rows_lhb.append({
                        "stock_code": code,
                        "trade_date": dt,
                        "event_id": f"{code}_{idx_d}",
                        "amount_cny": lhb_val,
                        "net_buy_cny": lhb_val * 0.2,
                    })
                rows_ind.append({
                    "stock_code": code,
                    "trade_date": dt,
                    "industry_l2": self.ind_map[code],
                })
                px = cl

        self._tables: dict[str, pd.DataFrame] = {
            "stock_daily": pd.DataFrame(rows_px),
            "daily_basic": pd.DataFrame(rows_db),
            "moneyflow": pd.DataFrame(rows_mf) if rows_mf else pd.DataFrame(),
            "lhb_detail_summary": pd.DataFrame(rows_lhb) if rows_lhb else pd.DataFrame(),
            "industry_pit": pd.DataFrame(rows_ind),
            "universe_csi500_pit": pd.DataFrame(
                [{"snapshot_date": all_dates[0], "stock_code": c} for c in self.codes]
            ),
            "stock_basic": pd.DataFrame(
                [{"stock_code": c, "name": f"STK_{i}", "is_st": False} for i, c in enumerate(self.codes)]
            ),
        }

    def read(self, dataset: str, request=None) -> pd.DataFrame:
        df = self._tables.get(dataset, pd.DataFrame()).copy()
        if df.empty or request is None:
            return df
        if "trade_date" in df.columns:
            if getattr(request, "start", None):
                df = df[pd.to_datetime(df["trade_date"]) >= pd.Timestamp(request.start)]
            if getattr(request, "end", None):
                df = df[pd.to_datetime(df["trade_date"]) <= pd.Timestamp(request.end)]
        if getattr(request, "codes", None) and "stock_code" in df.columns:
            df = df[df["stock_code"].isin(set(request.codes))]
        return df.reset_index(drop=True)

    def universe_history(self, pool: str, start: str, end: str | None = None) -> pd.DataFrame:
        del start, end
        assert pool == "csi500"
        return self._tables["universe_csi500_pit"].copy()

    def known_at(self, datasets: list[str], trade_dates: pd.Series) -> pd.Series:
        del datasets
        return pd.to_datetime(trade_dates) + pd.Timedelta(hours=18)


def test_registry_card_and_unified_inventory() -> None:
    registry = build_registry(PROJECT_ROOT)
    assert STRATEGY_ID in registry
    spec = registry[STRATEGY_ID]
    assert spec.hold_days == 30
    assert spec.entry_model == "next_vwap"
    assert spec.default_weight == 0.0
    assert spec.card_path.is_file()
    resolve_registry(PROJECT_ROOT, [STRATEGY_ID])

    cfg = run_config("unified_portfolio_v1", project_root=PROJECT_ROOT)
    row = next(a for a in cfg.allocations if a.strategy_id == STRATEGY_ID)
    assert row.allocation == 0.0
    assert row.enabled is True


def test_signal_generation_caps_and_zero_seed_determinism() -> None:
    provider = _SyntheticPITProvider(n_days=150, n_stocks=45)
    sig1, daily1 = build_csi500_micro_brar_gate_30d(
        "2025-05-01", "2025-08-01", data_provider=provider, top_n=25, exit_rank=40
    )
    sig2, daily2 = build_registry(PROJECT_ROOT)[STRATEGY_ID].builder(
        PROJECT_ROOT, "2025-05-01", "2025-08-01", data_provider=provider, top_n=25, exit_rank=40
    )
    assert not sig1.empty
    assert not daily1.empty
    pd.testing.assert_frame_equal(sig1, sig2)
    pd.testing.assert_frame_equal(daily1, daily2)
    # Single-stock weight cap <= 0.06 (+ float eps)
    assert float(sig1["target_weight"].max()) <= 0.06 + 1e-6
    # Total weight per signal_date <= 1.0 + eps
    day_sums = sig1.groupby("signal_date")["target_weight"].sum()
    assert (day_sums <= 1.0 + 1e-6).all()
    assert (day_sums > 0.5).all()


def test_strict_causality_5_cutoff_truncation() -> None:
    """Truncating future data must produce bit-for-bit identical signals on all prior dates."""
    full_provider = _SyntheticPITProvider(n_days=160, n_stocks=45)
    sig_full, _ = build_csi500_micro_brar_gate_30d(
        "2025-05-01", "2025-08-15", data_provider=full_provider, top_n=20, exit_rank=40
    )
    assert not sig_full.empty
    unique_dates = sorted(pd.to_datetime(sig_full["signal_date"]).unique())
    assert len(unique_dates) >= 2

    for cutoff in [105, 115, 125, 135, 145]:
        cutoff_dt = full_provider.dates[cutoff - 1]
        class _TruncatedProvider:
            def __init__(self, base, cut):
                self._base = base
                self._cut = cut
            def universe_history(self, pool, start, end=None):
                return self._base.universe_history(pool, start, end)
            def read(self, dataset, request=None):
                df = self._base.read(dataset, request)
                if not df.empty and "trade_date" in df.columns:
                    df = df[pd.to_datetime(df["trade_date"]) <= self._cut].reset_index(drop=True)
                return df
            def known_at(self, datasets, trade_dates):
                return self._base.known_at(datasets, trade_dates)
        trunc_provider = _TruncatedProvider(full_provider, cutoff_dt)
        sig_trunc, _ = build_csi500_micro_brar_gate_30d(
            "2025-05-01", str(cutoff_dt.date()), data_provider=trunc_provider, top_n=20, exit_rank=40
        )
        ref = sig_full[pd.to_datetime(sig_full["signal_date"]) <= cutoff_dt].reset_index(drop=True)
        pd.testing.assert_frame_equal(
            sig_trunc[["signal_date", "stock_code", "target_weight", "score_raw"]].reset_index(drop=True),
            ref[["signal_date", "stock_code", "target_weight", "score_raw"]].reset_index(drop=True),
            check_exact=False,
            rtol=1e-10,
            atol=1e-12,
        )


def test_sparse_landmine_pre_gate_excludes_extreme_stock() -> None:
    landmine = "sh.600001"
    provider = _SyntheticPITProvider(
        n_days=150, n_stocks=45, inject_landmine_stock=landmine
    )
    sig, _ = build_csi500_micro_brar_gate_30d(
        "2025-06-01", "2025-08-01", data_provider=provider, top_n=30, exit_rank=45
    )
    assert not sig.empty
    # Repeated limit-up + massive LHB stock must be excluded by pre-gate
    assert landmine not in set(sig["stock_code"].unique())


def test_graceful_fallback_without_optional_moneyflow_or_lhb() -> None:
    provider = _SyntheticPITProvider(
        n_days=150, n_stocks=45, with_moneyflow=False, with_lhb=False
    )
    sig, daily = build_csi500_micro_brar_gate_30d(
        "2025-05-01", "2025-08-01", data_provider=provider, top_n=20, exit_rank=40
    )
    assert not sig.empty
    assert not daily.empty


def test_card_blocks_st_even_when_provider_has_no_is_tradable_column():
    provider = _SyntheticPITProvider(n_days=150, n_stocks=45)
    provider._tables["st_flags_pit"] = provider._tables["stock_daily"][["trade_date", "stock_code"]].assign(is_st_pit=True)
    signals, _ = build_csi500_micro_brar_gate_30d("2025-05-01", "2025-08-01", data_provider=provider)
    assert signals.empty
