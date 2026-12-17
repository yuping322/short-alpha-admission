from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission_extensions.config import plugin as config_plugin
from short_alpha_admission_extensions.registry import resolve_registry
from short_alpha_admission_extensions.strategies.csi300_ortho4_alpha_buf import (
    HOLD_DAYS,
    STRATEGY_ID,
    _select_with_rank_buffer,
    build_csi300_ortho4_alpha_buf,
)


class _SyntheticProvider:
    """Minimal in-memory MarketDataProvider for deterministic causality tests."""

    def __init__(self, daily: pd.DataFrame, codes: list[str]) -> None:
        self._daily = daily.copy()
        self._codes = list(codes)
        self._basic = pd.DataFrame({
            "stock_code": self._codes,
            "name": [f"Stock_{i}" for i in range(len(self._codes))],
            "is_st": [False] * len(self._codes),
        })
        dates = sorted(pd.unique(self._daily["trade_date"]))
        self._universe = pd.DataFrame(
            [{"trade_date": dates[0], "stock_code": c, "index_code": "000300.SH"} for c in self._codes]
        )

    def read(self, dataset: str, request=None) -> pd.DataFrame:
        if dataset == "stock_daily":
            df = self._daily.copy()
            if request is not None:
                if getattr(request, "start", None):
                    df = df.loc[df["trade_date"] >= str(request.start)]
                if getattr(request, "end", None):
                    df = df.loc[df["trade_date"] <= str(request.end)]
                if getattr(request, "stock_codes", None):
                    df = df.loc[df["stock_code"].isin(request.stock_codes)]
            return df.reset_index(drop=True)
        if dataset == "stock_basic":
            return self._basic.copy()
        if dataset in {"universe_csi300_pit", "index_weight", "csi300_members"}:
            return self._universe.copy()
        return pd.DataFrame()

    def universe(self, pool: str, as_of: str | None = None) -> list[str]:
        del pool, as_of
        return list(self._codes)

    def universe_history(self, pool: str, start: str, end: str | None = None) -> pd.DataFrame:
        del pool, start, end
        dates = sorted(pd.unique(self._daily["trade_date"]))
        return pd.DataFrame(
            [{"snapshot_date": dates[0], "stock_code": c} for c in self._codes]
        )

    def available_datasets(self) -> list[str]:
        return ["stock_daily", "stock_basic", "universe_csi300_pit"]


def _make_synthetic_panel(seed: int = 42, n_stocks: int = 40, n_days: int = 180) -> tuple[pd.DataFrame, list[str]]:
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2025-06-02", periods=n_days).strftime("%Y-%m-%d").tolist()
    codes = [f"sh.60{i:04d}" for i in range(n_stocks)]
    rows = []
    for i, code in enumerate(codes):
        rets = rng.normal(0.0003, 0.015 + 0.0002 * i, size=n_days)
        close = 10.0 * np.cumprod(1.0 + rets)
        high = close * (1.0 + rng.uniform(0.005, 0.025, size=n_days))
        low = close * (1.0 - rng.uniform(0.005, 0.025, size=n_days))
        open_p = close * (1.0 + rng.uniform(-0.01, 0.01, size=n_days))
        vol = rng.uniform(1e6, 5e6, size=n_days) * (1.0 + 0.05 * (i % 5))
        amt = vol * close
        for d, o, h, lo, c, v, a in zip(dates, open_p, high, low, close, vol, amt):
            rows.append({
                "stock_code": code,
                "trade_date": d,
                "open": float(o),
                "high": float(h),
                "low": float(lo),
                "close": float(c),
                "volume": float(v),
                "amount_cny": float(a),
            })
    return pd.DataFrame(rows), codes


def test_registry_and_config_catalog_validate_strategy_card() -> None:
    root = Path(__file__).resolve().parents[1]
    specs = resolve_registry(root, [STRATEGY_ID])
    assert len(specs) == 1
    spec = specs[0]
    assert spec.strategy_id == STRATEGY_ID
    assert spec.hold_days == HOLD_DAYS
    assert spec.entry_model == "next_vwap"
    assert spec.card_path.is_file()

    cfg = config_plugin.run_config("csi300_ortho4_alpha_research", project_root=root)
    assert any(s.strategy_id == STRATEGY_ID and s.allocation == 0.0 for s in cfg.allocations)


def test_rank_buffer_retains_incumbent_within_exit_band() -> None:
    scores = pd.Series(
        {f"s{i:02d}": float(100 - i) for i in range(1, 31)},
        name="score",
    )
    # s12 is rank 12 (within exit_rank=15 -> keep); s20 is rank 20 (>15 -> drop)
    held = {"s12", "s20"}
    chosen, _ = _select_with_rank_buffer(scores, held, top_n=5, exit_rank=15, min_names=3)
    assert len(chosen) == 5
    assert "s12" in chosen
    assert "s20" not in chosen
    assert chosen[0] == "s12"
    assert set(chosen[1:]) == {"s01", "s02", "s03", "s04"}


def test_strict_causality_no_future_leakage() -> None:
    daily, codes = _make_synthetic_panel(seed=7, n_stocks=35, n_days=190)
    root = Path(__file__).resolve().parents[1]

    sig_base, obs_base = build_csi300_ortho4_alpha_buf(
        root,
        "2025-11-01",
        "2026-02-20",
        data_provider=_SyntheticProvider(daily, codes),
        top_n=10,
        exit_rank=20,
    )
    assert not sig_base.empty
    assert not obs_base.empty
    assert set(["signal_date", "stock_code", "raw_weight", "signal_score", "strategy_id", "hold_days"]).issubset(sig_base.columns)
    weight_sums = sig_base.groupby("signal_date")["raw_weight"].sum()
    assert np.allclose(weight_sums.to_numpy(), 1.0, atol=1e-9)

    # Mutate all data strictly AFTER the first signal date; signals on that date MUST be identical.
    first_sig_date = str(sig_base["signal_date"].min())
    mutated = daily.copy()
    future_mask = mutated["trade_date"] > first_sig_date
    mutated.loc[future_mask, "close"] *= 3.7
    mutated.loc[future_mask, "high"] *= 4.1
    mutated.loc[future_mask, "volume"] *= 9.5
    mutated.loc[future_mask, "amount_cny"] *= 11.2

    sig_mut, _ = build_csi300_ortho4_alpha_buf(
        root,
        "2025-11-01",
        "2026-02-20",
        data_provider=_SyntheticProvider(mutated, codes),
        top_n=10,
        exit_rank=20,
    )
    a = sig_base.loc[sig_base["signal_date"] == first_sig_date].sort_values("stock_code").reset_index(drop=True)
    b = sig_mut.loc[sig_mut["signal_date"] == first_sig_date].sort_values("stock_code").reset_index(drop=True)
    pd.testing.assert_frame_equal(a[["stock_code", "signal_score", "raw_weight"]], b[["stock_code", "signal_score", "raw_weight"]])
