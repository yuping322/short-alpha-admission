from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission_extensions.config import plugin as config_plugin
from short_alpha_admission_extensions.registry import resolve_registry
from short_alpha_admission_extensions.strategies.csi300_defensive_ortho_buf import (
    STRATEGY_ID as TRACK_A_ID,
    build_csi300_defensive_ortho_buf,
)
from short_alpha_admission_extensions.strategies.csi500_pv_val_ortho_buf import (
    STRATEGY_ID as TRACK_B_ID,
    build_csi500_pv_val_ortho_buf,
)
from short_alpha_admission_extensions.strategies.ortho_multifactor_common import (
    select_buffered_with_industry_cap,
)


class _RichSyntheticProvider:
    def __init__(self, daily: pd.DataFrame, basic: pd.DataFrame, ind: pd.DataFrame, codes: list[str]) -> None:
        self._daily = daily.copy()
        self._db = basic.copy()
        self._ind = ind.copy()
        self._codes = list(codes)
        self._stock_basic = pd.DataFrame({
            "stock_code": self._codes,
            "name": [f"S_{i}" for i in range(len(self._codes))],
            "is_st": [False] * len(self._codes),
        })

    def universe(self, pool: str, as_of: str | None = None) -> list[str]:
        del pool, as_of
        return list(self._codes)

    def universe_history(self, pool: str, start: str, end: str | None = None) -> pd.DataFrame:
        del pool, start, end
        d0 = sorted(pd.unique(self._daily["trade_date"]))[0]
        return pd.DataFrame({"snapshot_date": d0, "stock_code": self._codes})

    def read(self, dataset: str, request=None) -> pd.DataFrame:
        if dataset == "stock_daily":
            df = self._daily
        elif dataset == "daily_basic":
            df = self._db
        elif dataset == "industry":
            return self._ind.copy()
        elif dataset == "stock_basic":
            return self._stock_basic.copy()
        else:
            return pd.DataFrame()
        if request is not None:
            if getattr(request, "start", None):
                df = df.loc[df["trade_date"] >= str(request.start)]
            if getattr(request, "end", None):
                df = df.loc[df["trade_date"] <= str(request.end)]
            if getattr(request, "stock_codes", None):
                df = df.loc[df["stock_code"].isin(request.stock_codes)]
        return df.reset_index(drop=True)

    def available_datasets(self) -> list[str]:
        return ["stock_daily", "daily_basic", "industry", "stock_basic"]


def _make_panel(seed: int = 11, n_stocks: int = 40, n_days: int = 180):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2025-06-02", periods=n_days).strftime("%Y-%m-%d").tolist()
    codes = [f"sh.60{i:04d}" for i in range(n_stocks)]
    industries = [f"IND_{i % 6}" for i in range(n_stocks)]
    ind_df = pd.DataFrame({"stock_code": codes, "industry_l1": industries})
    d_rows, b_rows = [], []
    for i, code in enumerate(codes):
        rets = rng.normal(0.0002, 0.015 + 0.0002 * i, size=n_days)
        close = 10.0 * np.cumprod(1.0 + rets)
        high = close * (1.0 + rng.uniform(0.005, 0.025, size=n_days))
        low = close * (1.0 - rng.uniform(0.005, 0.025, size=n_days))
        open_p = close * (1.0 + rng.uniform(-0.012, 0.012, size=n_days))
        vol = rng.uniform(1e6, 5e6, size=n_days) * (1.0 + 0.05 * (i % 5))
        amt = vol * close
        tf = rng.uniform(0.5, 4.0, size=n_days)
        pb = np.clip(1.0 + 0.1 * (i % 10) + rng.normal(0, 0.1, size=n_days), 0.3, 15.0)
        cmv = (5e9 + i * 2e8) * (close / 10.0)
        dv = np.full(n_days, 1.0 + 0.2 * (i % 5))
        for d, o, h, lo, c, v, a, t, p, m, dv_i in zip(dates, open_p, high, low, close, vol, amt, tf, pb, cmv, dv):
            d_rows.append({"stock_code": code, "trade_date": d, "open": o, "high": h, "low": lo, "close": c, "volume": v, "amount_cny": a})
            b_rows.append({"stock_code": code, "trade_date": d, "turnover_rate_f_pct": t, "pb": p, "circ_mv_cny": m, "dv_ttm": dv_i})
    return pd.DataFrame(d_rows), pd.DataFrame(b_rows), ind_df, codes


def test_both_tracks_registered_and_cards_valid() -> None:
    root = Path(__file__).resolve().parents[1]
    specs = resolve_registry(root, [TRACK_A_ID, TRACK_B_ID])
    assert {s.strategy_id for s in specs} == {TRACK_A_ID, TRACK_B_ID}
    cfg = config_plugin.run_config("ortho_multifactor_tracks_research", project_root=root)
    ids = {a.strategy_id for a in cfg.allocations}
    assert ids == {TRACK_A_ID, TRACK_B_ID}
    assert all(a.allocation == 0.0 for a in cfg.allocations)


def test_industry_cap_enforced_strictly() -> None:
    # 20 stocks all in IND_A have top scores, 20 in IND_B..IND_E have lower scores
    scores = pd.Series({f"s{i:02d}": float(100 - i) for i in range(40)})
    ind = pd.Series({f"s{i:02d}": "IND_A" if i < 20 else f"IND_{i % 5}" for i in range(40)})
    chosen, _, weights = select_buffered_with_industry_cap(
        scores, set(), industry=ind, top_n=10, exit_rank=20, max_industry_weight=0.20, weight_scheme="equal"
    )
    assert len(chosen) == 10
    assert sum(1 for c in chosen if ind[c] == "IND_A") <= 2
    assert np.isclose(weights.sum(), 1.0)


def test_track_a_and_b_strict_zero_lookahead() -> None:
    daily, basic, ind, codes = _make_panel(seed=19)
    root = Path(__file__).resolve().parents[1]
    for builder, pool in [
        (build_csi300_defensive_ortho_buf, "csi300"),
        (build_csi500_pv_val_ortho_buf, "csi500"),
    ]:
        sig1, _ = builder(
            root, "2025-11-01", "2026-02-20",
            data_provider=_RichSyntheticProvider(daily, basic, ind, codes),
            top_n=10, exit_rank=20, pool=pool,
        )
        assert not sig1.empty
        assert np.allclose(sig1.groupby("signal_date")["raw_weight"].sum().to_numpy(), 1.0, atol=1e-6)
        canonical, _ = builder(
            root, "2025-11-01", "2026-02-20",
            data_provider=_RichSyntheticProvider(
                daily.rename(columns={"volume": "volume_shares"}), basic, ind, codes,
            ),
            top_n=10, exit_rank=20, pool=pool,
        )
        pd.testing.assert_series_equal(
            canonical["volume_shares"], canonical["volume"], check_names=False,
        )
        pd.testing.assert_frame_equal(canonical[sig1.columns], sig1)

        d0 = str(sig1["signal_date"].min())
        d_mut = daily.copy()
        b_mut = basic.copy()
        d_mut.loc[d_mut["trade_date"] > d0, ["close", "high", "volume", "amount_cny"]] *= 4.2
        b_mut.loc[b_mut["trade_date"] > d0, ["pb", "turnover_rate_f_pct", "circ_mv_cny"]] *= 3.3

        sig2, _ = builder(
            root, "2025-11-01", "2026-02-20",
            data_provider=_RichSyntheticProvider(d_mut, b_mut, ind, codes),
            top_n=10, exit_rank=20, pool=pool,
        )
        a = sig1.loc[sig1["signal_date"] == d0].sort_values("stock_code").reset_index(drop=True)
        b = sig2.loc[sig2["signal_date"] == d0].sort_values("stock_code").reset_index(drop=True)
        pd.testing.assert_frame_equal(
            a[["stock_code", "signal_score", "raw_weight"]],
            b[["stock_code", "signal_score", "raw_weight"]],
        )
