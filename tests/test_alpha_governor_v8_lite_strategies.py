"""Unit and contract tests for Alpha-Governor v8.0 dual strategies in SAA."""

from __future__ import annotations

import ast
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.plugins.registry import build_registry, resolve_registry
from short_alpha_admission_extensions.strategies import (
    build_alpha_governor_fortress_v8_lite,
    build_alpha_governor_multiasset_3sleeve_v8_lite,
    build_three_sleeve_ma60_targets_lite,
    compute_three_sleeve_weights_frame_lite,
    simulate_three_sleeve_ma60_lite,
)
from short_alpha_admission_extensions.strategies.alpha_governor_fortress_v8_lite import (
    SUPPORTED_ENGINES,
    score_fortress_cross_section,
    select_buffered_sqrtcap_weights,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
STRAT_DIR = PROJECT_ROOT / "extensions" / "src" / "short_alpha_admission_extensions" / "strategies"


def _make_equity_panel(n_dates: int = 45, n_stocks: int = 90) -> tuple[pd.DataFrame, pd.DataFrame]:
    dates = pd.bdate_range("2025-01-02", periods=n_dates)
    industries = [f"IND_{i % 6}" for i in range(n_stocks)]
    codes = [f"{i + 1:06d}.SZ" for i in range(n_stocks)]

    daily_rows: list[dict[str, object]] = []
    basic_rows: list[dict[str, object]] = []
    for s_idx, code in enumerate(codes):
        px = 10.0 + (s_idx % 10)
        for d_idx, dt in enumerate(dates):
            drift = 0.0005 * ((s_idx % 5) - 2) + 0.002 * np.sin((d_idx + s_idx) / 7.0)
            px = max(2.0, px * (1.0 + drift))
            daily_rows.append({
                "trade_date": dt,
                "stock_code": code,
                "open": px * 0.998,
                "high": px * 1.01,
                "low": px * 0.99,
                "close": px,
                "amount_cny": 50_000_000.0 + s_idx * 500_000.0,
                "industry": industries[s_idx],
            })
            basic_rows.append({
                "trade_date": dt,
                "stock_code": code,
                "pe_ttm": 8.0 + (s_idx % 20),
                "pb": 0.9 + 0.1 * (s_idx % 15),
                "dv_ttm": 0.01 + 0.002 * (s_idx % 10),
                "circ_mv_cny": 5e9 + s_idx * 2e8,
                "turnover_rate_f_pct": 0.5 + 0.08 * (s_idx % 12),
                "roe_ttm": 0.05 + 0.015 * (s_idx % 10),
            })
    return pd.DataFrame(daily_rows), pd.DataFrame(basic_rows)


def _make_etf_close_frame(n_dates: int = 160) -> pd.DataFrame:
    dates = pd.bdate_range("2025-01-02", periods=n_dates)
    t = np.arange(n_dates, dtype=float)
    # Equity trends down in middle to trigger MA60 -> Treasury park
    eq = 4.0 * np.exp(0.0004 * t - 0.18 * np.exp(-((t - 95.0) / 18.0) ** 2))
    gold = 5.0 * np.exp(0.0005 * t + 0.02 * np.sin(t / 11.0))
    ndx = 1.4 * np.exp(0.0008 * t + 0.04 * np.sin(t / 9.0))
    bond = 110.0 * np.exp(0.00015 * t)
    return pd.DataFrame(
        {
            "510300.SH": eq,
            "518880.SH": gold,
            "513100.SH": ndx,
            "511260.SH": bond,
        },
        index=dates,
    )


class _DummyProvider:
    def __init__(self, tables: dict[str, pd.DataFrame]) -> None:
        self._tables = tables

    def read(self, table: str, request: object) -> pd.DataFrame:
        del request
        if table not in self._tables:
            raise KeyError(table)
        return self._tables[table].copy()


def test_zero_external_imports_and_zero_rng_seeds() -> None:
    forbidden_imports = {"alpha_governor", "sklearn"}
    forbidden_attrs = {"default_rng", "KMeans", "kmeans", "PCA"}
    for fname in ("alpha_governor_fortress_v8_lite.py", "alpha_governor_multiasset_3sleeve_v8_lite.py"):
        src = (STRAT_DIR / fname).read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden_imports
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden_imports
            elif isinstance(node, ast.Attribute):
                assert node.attr not in forbidden_attrs
            elif isinstance(node, ast.Name):
                assert node.id not in forbidden_attrs


def test_registry_and_cards_resolve_as_shadow_only() -> None:
    registry = build_registry(PROJECT_ROOT)
    for sid, expected_entry in (
        ("alpha_governor_fortress_v8_lite", "next_vwap"),
        ("alpha_governor_multiasset_3sleeve_v8_lite", "next_open"),
    ):
        assert sid in registry
        spec = registry[sid]
        assert spec.default_weight == 0.0
        assert spec.role == "Window"
        assert spec.hold_days == 20
        assert spec.entry_model == expected_entry
    resolved = resolve_registry(
        PROJECT_ROOT,
        ["alpha_governor_fortress_v8_lite", "alpha_governor_multiasset_3sleeve_v8_lite"],
    )
    assert len(resolved) == 2


def test_fortress_v8_engines_determinism_and_caps() -> None:
    daily, basic = _make_equity_panel(n_dates=45, n_stocks=90)
    provider = _DummyProvider({"stock_daily": daily, "daily_basic": basic})

    for eng in sorted(SUPPORTED_ENGINES):
        sig1, _ = build_alpha_governor_fortress_v8_lite(
            start="2025-01-02",
            end="2025-03-10",
            data_provider=provider,
            engine=eng,
        )
        sig2, _ = build_alpha_governor_fortress_v8_lite(
            start="2025-01-02",
            end="2025-03-10",
            data_provider=provider,
            engine=eng,
        )
        assert not sig1.empty
        pd.testing.assert_frame_equal(sig1, sig2)
        for _, grp in sig1.groupby("signal_date"):
            assert len(grp) <= 30
            assert grp["target_weight"].sum() == pytest.approx(1.0, abs=1e-4)
            assert grp["target_weight"].max() <= 0.06 + 1e-4

    # Industry cap check directly on helper
    day = daily[daily["trade_date"].eq(daily["trade_date"].max())].merge(
        basic[basic["trade_date"].eq(basic["trade_date"].max())],
        on=["stock_code", "trade_date"],
    )
    scores = score_fortress_cross_section(day, engine="eq_blend")
    w = select_buffered_sqrtcap_weights(
        day,
        scores,
        top_n=30,
        exit_rank=80,
        max_single_weight=0.06,
        max_industry_weight=0.20,
    )
    ind_map = day.set_index("stock_code")["industry"]
    ind_weights = w.groupby(ind_map.reindex(w.index)).sum()
    assert ind_weights.max() <= 0.20 + 1e-4


def test_fortress_v8_rejects_invalid_engine() -> None:
    daily, basic = _make_equity_panel(n_dates=10, n_stocks=20)
    provider = _DummyProvider({"stock_daily": daily, "daily_basic": basic})
    with pytest.raises(ValueError, match="unsupported engine"):
        build_alpha_governor_fortress_v8_lite(
            start="2025-01-02",
            end="2025-01-20",
            data_provider=provider,
            engine="kmeans_random",
        )


def test_multiasset_3sleeve_invvol_ma60_treasury_park_and_builder() -> None:
    close_df = _make_etf_close_frame(160)
    inv_w = compute_three_sleeve_weights_frame_lite(close_df)
    assert np.allclose(inv_w.sum(axis=1), 1.0)
    assert (inv_w >= 0.0).all().all()

    targets = build_three_sleeve_ma60_targets_lite(close_df, rebalance_step=1)
    assert np.allclose(targets.sum(axis=1), 1.0)
    # During equity drawdown trough, Treasury weight must turn strictly positive
    assert float(targets["511260.SH"].max()) > 0.0

    sim = simulate_three_sleeve_ma60_lite(close_df)
    assert len(sim["nav"]) == len(close_df)
    assert np.isfinite(sim["cagr"])
    assert np.isfinite(sim["sharpe"])
    assert sim["max_drawdown"] <= 0.0

    long_rows = (
        close_df.stack()
        .rename("close")
        .reset_index()
        .rename(columns={"level_0": "trade_date", "level_1": "stock_code"})
    )
    provider = _DummyProvider({"etf_daily": long_rows})
    sig, _ = build_alpha_governor_multiasset_3sleeve_v8_lite(
        start="2025-01-02",
        end="2025-08-30",
        data_provider=provider,
    )
    assert not sig.empty
    for _, grp in sig.groupby("signal_date"):
        assert grp["target_weight"].sum() == pytest.approx(1.0, abs=1e-4)
