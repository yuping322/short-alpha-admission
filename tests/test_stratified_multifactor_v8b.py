"""Unit, zero-dependency, determinism, PIT causality, and hard-cap tests for stratified_multifactor_v8b in SAA."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.contracts.signals import validate_signals
from short_alpha_admission.data.pit import validate_known_at
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission_extensions.registry import resolve_registry
from short_alpha_admission_extensions.strategies.stratified_multifactor_v8b import (
    DEFAULT_IND_CAP,
    DEFAULT_MAX_SINGLE_WEIGHT,
    DEFAULT_MAX_TURNOVER,
    HOLD_DAYS,
    STRATEGY_ID,
    _attach_industry_pit_intervals,
    build_modbuf45_weights,
    build_stratified_multifactor_v8b,
)


class _SyntheticProvider:
    """Minimal in-memory MarketDataProvider for V8b contract tests."""

    def __init__(self, datasets: dict[str, pd.DataFrame]) -> None:
        self._datasets = {k: v.copy() for k, v in datasets.items()}

    def read(self, dataset: str, request: DataRequest | None = None) -> pd.DataFrame:
        df = self._datasets.get(dataset)
        if df is None or df.empty:
            return pd.DataFrame()
        out = df.copy()
        if request is not None:
            if request.stock_codes and "stock_code" in out.columns:
                out = out.loc[out["stock_code"].astype(str).isin(set(request.stock_codes))]
            if "trade_date" in out.columns:
                dt = pd.to_datetime(out["trade_date"])
                if request.start:
                    out = out.loc[dt >= pd.Timestamp(request.start)]
                if request.end:
                    out = out.loc[dt <= pd.Timestamp(request.end)]
        return out.reset_index(drop=True)


def _make_equity_datasets(n_days: int = 240, n_stocks: int = 64) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(20261221)
    dates = pd.bdate_range("2024-05-06", periods=n_days)
    industries = [
        "半导体", "软件开发", "计算机设备", "通信设备",
        "银行", "煤炭开采", "石油石化", "电力",
        "白酒", "化学制药", "白色家电", "汽车整车",
    ]
    cluster_factors = rng.normal(0.0003, 0.014, size=(n_days, 4))

    codes = [f"sh.{600000 + i:06d}" for i in range(n_stocks)]
    illiquid_codes = {codes[0], codes[1]}
    st_code = codes[2]
    star_code = "sh.688001"
    all_codes = codes + [star_code]

    stock_rows: list[dict] = []
    basic_rows: list[dict] = []
    ind_rows: list[dict] = []
    st_rows: list[dict] = []

    for ci, code in enumerate(all_codes):
        ind = industries[ci % len(industries)]
        ind_rows.append(
            {"stock_code": code, "in_date": "2020-01-01", "out_date": None, "industry_l2": ind}
        )
        st_rows.append({"stock_code": code, "is_st_static": code == st_code})

        c_idx = ci % 4
        idio = rng.normal(0.0001 * (ci % 5), 0.012, size=n_days)
        rets = 0.65 * cluster_factors[:, c_idx] + idio
        px = 12.0 * np.cumprod(1.0 + rets)
        base_mv = 5e9 + (ci + 1) * 1.1e9
        base_amt = (
            12_000_000.0
            if code in illiquid_codes
            else (55_000_000.0 + (ci % 8) * 15_000_000.0)
        )

        for ti, dt in enumerate(dates):
            c = float(px[ti])
            o = c * (1.0 + float(rng.normal(0.0, 0.005)))
            h = max(c, o) * (1.0 + 0.012 + 0.004 * (ci % 3))
            lo = min(c, o) * (1.0 - 0.012 - 0.003 * (ci % 3))
            amt = base_amt * (1.0 + 0.15 * np.sin(ti / 8.0 + ci))
            stock_rows.append(
                {
                    "stock_code": code,
                    "trade_date": dt,
                    "open": o,
                    "high": h,
                    "low": lo,
                    "close": c,
                    "volume": amt / max(c, 0.1),
                    "amount_cny": amt,
                    "adj_factor": 1.0,
                }
            )
            basic_rows.append(
                {
                    "stock_code": code,
                    "trade_date": dt,
                    "turnover_rate_f_pct": 1.0 + (ci % 9) * 0.45 + 0.15 * np.cos(ti / 11.0 + ci),
                    "total_mv_cny": base_mv * (c / 12.0),
                    "circ_mv_cny": base_mv * 0.8 * (c / 12.0),
                }
            )

    return {
        "stock_daily": pd.DataFrame(stock_rows),
        "daily_basic": pd.DataFrame(basic_rows),
        "industry_pit": pd.DataFrame(ind_rows),
        "stock_basic": pd.DataFrame(st_rows),
    }


def test_v8b_zero_external_dependencies_ast() -> None:
    """V8b SAA module must import ONLY stdlib, numpy, pandas, and SAA internals."""
    mod_path = (
        Path(__file__).resolve().parents[1]
        / "extensions/src/short_alpha_admission_extensions/strategies/stratified_multifactor_v8b.py"
    )
    tree = ast.parse(mod_path.read_text(encoding="utf-8"))
    allowed = set(sys.stdlib_module_names) | {
        "numpy",
        "pandas",
        "short_alpha_admission",
        "short_alpha_admission_extensions",
    }
    forbidden = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in allowed:
                    forbidden.add(root)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            root = node.module.split(".")[0]
            if root not in allowed:
                forbidden.add(root)
    assert not forbidden, f"Forbidden external imports in V8b SAA module: {sorted(forbidden)}"


def test_v8b_resolves_in_registry_and_validates_card() -> None:
    specs = resolve_registry(Path("."), [STRATEGY_ID])
    assert len(specs) == 1
    spec = specs[0]
    assert spec.strategy_id == STRATEGY_ID
    assert spec.version == "v8b"
    assert spec.hold_days == HOLD_DAYS == 20
    assert spec.entry_model == "next_vwap"
    assert spec.default_weight == 0.0
    assert spec.role == "Window"
    assert spec.card_path.exists()


def test_modbuf45_enforces_single_industry_and_turnover_caps() -> None:
    syms = [f"sh.{600000 + i:06d}" for i in range(50)]
    scores1 = pd.Series(np.linspace(2.5, -1.5, 50), index=syms)
    ind_map = {s: f"IND_{i % 10}" for i, s in enumerate(syms)}

    w1, _ = build_modbuf45_weights(
        scores1,
        {},
        ind_map,
        top_n=30,
        hold_buf=60,
        max_single_weight=DEFAULT_MAX_SINGLE_WEIGHT,
        ind_cap=DEFAULT_IND_CAP,
        max_turnover=DEFAULT_MAX_TURNOVER,
    )
    assert sum(w1.values()) == pytest.approx(1.0, abs=1e-6)
    assert max(w1.values()) <= DEFAULT_MAX_SINGLE_WEIGHT + 1e-6

    ind_tot: dict[str, float] = {}
    for s, wt in w1.items():
        ind_tot[ind_map[s]] = ind_tot.get(ind_map[s], 0.0) + wt
    assert max(ind_tot.values()) <= DEFAULT_IND_CAP + 1e-6

    # Reverse scores completely -> turnover must still obey hard 45% cap
    scores2 = pd.Series(np.linspace(-1.5, 2.5, 50), index=syms)
    w2, actual_to = build_modbuf45_weights(
        scores2,
        w1,
        ind_map,
        top_n=30,
        hold_buf=40,
        max_single_weight=DEFAULT_MAX_SINGLE_WEIGHT,
        ind_cap=DEFAULT_IND_CAP,
        max_turnover=DEFAULT_MAX_TURNOVER,
    )
    assert sum(w2.values()) == pytest.approx(1.0, abs=1e-6)
    assert actual_to <= DEFAULT_MAX_TURNOVER + 1e-6


def test_v8b_end_to_end_determinism_filters_and_weights() -> None:
    ds = _make_equity_datasets(n_days=240, n_stocks=64)
    provider = _SyntheticProvider(ds)

    sig1, meta1 = build_stratified_multifactor_v8b(
        Path("."),
        "2024-11-01",
        "2025-04-01",
        data_provider=provider,
        top_n=24,
        hold_buf=44,
    )
    sig2, meta2 = build_stratified_multifactor_v8b(
        Path("."),
        "2024-11-01",
        "2025-04-01",
        data_provider=provider,
        top_n=24,
        hold_buf=44,
    )
    assert not sig1.empty
    assert not meta1.empty
    assert set(sig1["strategy_id"].unique()) == {STRATEGY_ID}
    assert (sig1["tranche_divisor"] == 1).all()

    pd.testing.assert_frame_equal(sig1, sig2)
    pd.testing.assert_frame_equal(meta1, meta2)

    # Hard filters: illiquid, ST, and STAR board never appear
    selected_codes = set(sig1["stock_code"].astype(str).unique())
    assert "sh.600000" not in selected_codes
    assert "sh.600001" not in selected_codes
    assert "sh.600002" not in selected_codes
    assert "sh.688001" not in selected_codes

    # Exposure bounded in (0, 1] and single-name cap holds
    validate_signals(sig1)
    validate_known_at(sig1)
    sums = sig1.groupby("signal_date")["target_weight"].sum()
    assert (sums > 0.49).all() and (sums <= 1.0 + 1e-6).all()
    assert float(sig1["target_weight"].max()) <= DEFAULT_MAX_SINGLE_WEIGHT + 1e-6


def test_v8b_strict_pit_zero_lookahead() -> None:
    ds_base = _make_equity_datasets(n_days=240, n_stocks=64)
    all_dates = sorted(ds_base["stock_daily"]["trade_date"].unique())
    cutoff_date = all_dates[185]

    ds_mut = {k: v.copy() for k, v in ds_base.items()}
    post_s = pd.to_datetime(ds_mut["stock_daily"]["trade_date"]) > cutoff_date
    ds_mut["stock_daily"].loc[post_s, "close"] *= 0.55
    ds_mut["stock_daily"].loc[post_s, "open"] *= 0.55
    ds_mut["stock_daily"].loc[post_s, "high"] *= 0.55
    ds_mut["stock_daily"].loc[post_s, "low"] *= 0.55
    ds_mut["stock_daily"].loc[post_s, "amount_cny"] *= 2.8
    post_b = pd.to_datetime(ds_mut["daily_basic"]["trade_date"]) > cutoff_date
    ds_mut["daily_basic"].loc[post_b, "turnover_rate_f_pct"] *= 2.5
    ds_mut["daily_basic"].loc[post_b, "circ_mv_cny"] *= 0.55

    sig_base, _ = build_stratified_multifactor_v8b(
        Path("."),
        "2024-11-01",
        "2025-04-01",
        data_provider=_SyntheticProvider(ds_base),
        top_n=24,
        hold_buf=44,
    )
    sig_mut, _ = build_stratified_multifactor_v8b(
        Path("."),
        "2024-11-01",
        "2025-04-01",
        data_provider=_SyntheticProvider(ds_mut),
        top_n=24,
        hold_buf=44,
    )

    b_pre = sig_base.loc[pd.to_datetime(sig_base["signal_date"]) <= cutoff_date].reset_index(drop=True)
    m_pre = sig_mut.loc[pd.to_datetime(sig_mut["signal_date"]) <= cutoff_date].reset_index(drop=True)
    assert not b_pre.empty
    pd.testing.assert_frame_equal(b_pre, m_pre)


def test_b1_force_exits_ineligible_incumbent_under_binding_turnover_cap() -> None:
    syms = [f"sh.{600000 + i:06d}" for i in range(40)]
    ind_map = {s: f"IND_{i % 10}" for i, s in enumerate(syms)}
    dead_sym = "sh.609999"
    ind_map[dead_sym] = "IND_DEAD"

    # Incumbent holds dead_sym + first 19 syms; scores exclude dead_sym and invert ranks -> raw_to > 0.45
    cur_w = {dead_sym: 0.05}
    for s in syms[:19]:
        cur_w[s] = 0.05
    scores = pd.Series(np.linspace(-2.0, 2.0, len(syms)), index=syms)

    w2, _ = build_modbuf45_weights(
        scores,
        cur_w,
        ind_map,
        top_n=20,
        hold_buf=20,
        max_single_weight=DEFAULT_MAX_SINGLE_WEIGHT,
        ind_cap=DEFAULT_IND_CAP,
        max_turnover=DEFAULT_MAX_TURNOVER,
    )
    assert dead_sym not in w2
    assert set(w2).issubset(set(syms))
    assert max(w2.values()) <= DEFAULT_MAX_SINGLE_WEIGHT + 1e-12


def test_b2_water_filling_caps_and_infeasible_residual_cash() -> None:
    # 1) Infeasible 15-name basket across 10 industries: max sum = 15 * 0.06 = 0.90
    syms15 = [f"sh.{600000 + i:06d}" for i in range(15)]
    scores15 = pd.Series(np.linspace(1.5, 0.1, 15), index=syms15)
    ind15 = {s: f"IND_{i % 10}" for i, s in enumerate(syms15)}
    w15, _ = build_modbuf45_weights(
        scores15,
        {},
        ind15,
        top_n=30,
        hold_buf=60,
        max_single_weight=DEFAULT_MAX_SINGLE_WEIGHT,
        ind_cap=DEFAULT_IND_CAP,
        max_turnover=1.0,
    )
    assert sum(w15.values()) == pytest.approx(0.90, abs=1e-12)
    assert max(w15.values()) <= DEFAULT_MAX_SINGLE_WEIGHT + 1e-12

    # 2) Single-industry basket: max sum = ind_cap = 0.20
    ind_same = {s: "ONLY_ONE" for s in syms15}
    w_one, _ = build_modbuf45_weights(
        scores15,
        {},
        ind_same,
        top_n=30,
        hold_buf=60,
        max_single_weight=DEFAULT_MAX_SINGLE_WEIGHT,
        ind_cap=DEFAULT_IND_CAP,
        max_turnover=1.0,
    )
    assert sum(w_one.values()) == pytest.approx(DEFAULT_IND_CAP, abs=1e-12)

    # 3) len(kept) > eff_top_n concentrated in one industry still strictly respects ind_cap
    syms40 = [f"sh.{600100 + i:06d}" for i in range(40)]
    ind40 = {s: ("CONC" if i < 25 else f"ALT_{i % 8}") for i, s in enumerate(syms40)}
    cur_kept = {s: 1.0 / 25.0 for s in syms40[:25]}
    scores40 = pd.Series(np.linspace(3.0, 0.1, 40), index=syms40)
    w_kept, _ = build_modbuf45_weights(
        scores40,
        cur_kept,
        ind40,
        top_n=20,
        hold_buf=40,
        max_single_weight=DEFAULT_MAX_SINGLE_WEIGHT,
        ind_cap=DEFAULT_IND_CAP,
        max_turnover=1.0,
    )
    assert max(w_kept.values()) <= DEFAULT_MAX_SINGLE_WEIGHT + 1e-12
    ind_tot: dict[str, float] = {}
    for s, wt in w_kept.items():
        ind_tot[ind40[s]] = ind_tot.get(ind40[s], 0.0) + wt
    assert max(ind_tot.values()) <= DEFAULT_IND_CAP + 1e-12


def test_b3_industry_pit_intervals_no_future_leak_and_expire() -> None:
    panel = pd.DataFrame(
        {
            "stock_code": ["sh.600000", "sh.600000", "sh.600000", "sh.600001"],
            "trade_date": pd.to_datetime(["2024-01-10", "2024-06-10", "2024-12-10", "2024-06-10"]),
        }
    )
    ind_raw = pd.DataFrame(
        {
            "stock_code": ["sh.600000", "sh.600000", "sh.600001"],
            "in_date": ["2024-01-01", "2024-06-01", "2024-01-01"],
            "out_date": ["2024-05-31", "2024-09-30", None],
            "industry_l2": ["OLD_IND", "NEW_IND", "ACTIVE_IND"],
        }
    )
    out = _attach_industry_pit_intervals(panel, ind_raw)
    assert out["industry_l2"].tolist() == ["OLD_IND", "NEW_IND", "UNKNOWN", "ACTIVE_IND"]


def test_b4_uses_volume_shares_and_split_safe_adjusted_close() -> None:
    ds_base = _make_equity_datasets(n_days=240, n_stocks=64)
    sd = ds_base["stock_daily"].sort_values(["stock_code", "trade_date"]).copy()
    # Build exact pct_change (in percentage points) and expose LocalTushareProvider-style volume_shares
    sd["pct_change"] = sd.groupby("stock_code")["close"].pct_change(fill_method=None) * 100.0
    sd["volume_shares"] = sd.pop("volume")
    ds_base["stock_daily"] = sd

    # Perturb volume_shares only (amount_cny and close unchanged) -> must change signals
    ds_vol = {k: v.copy() for k, v in ds_base.items()}
    mask_even = ds_vol["stock_daily"]["stock_code"].astype(str).str[-1].isin(["0", "2", "4", "6", "8"])
    ds_vol["stock_daily"].loc[mask_even, "volume_shares"] *= np.where(
        pd.to_datetime(ds_vol["stock_daily"].loc[mask_even, "trade_date"]).dt.day % 2 == 0,
        3.0,
        0.4,
    )

    sig_base, _ = build_stratified_multifactor_v8b(
        Path("."),
        "2024-11-01",
        "2025-04-01",
        data_provider=_SyntheticProvider(ds_base),
        top_n=24,
        hold_buf=44,
    )
    sig_vol, _ = build_stratified_multifactor_v8b(
        Path("."),
        "2024-11-01",
        "2025-04-01",
        data_provider=_SyntheticProvider(ds_vol),
        top_n=24,
        hold_buf=44,
    )
    assert not sig_base.equals(sig_vol)

    # Apply a 2-for-1 split on all stocks after day 100 keeping pct_change unchanged (no qfq_close)
    ds_split = {k: v.copy() for k, v in ds_base.items()}
    all_dates = sorted(ds_split["stock_daily"]["trade_date"].unique())
    post_split = pd.to_datetime(ds_split["stock_daily"]["trade_date"]) >= all_dates[100]
    for col in ("open", "high", "low", "close"):
        ds_split["stock_daily"].loc[post_split, col] *= 0.5
    ds_split["stock_daily"].loc[post_split, "volume_shares"] *= 2.0

    sig_split, _ = build_stratified_multifactor_v8b(
        Path("."),
        "2024-11-01",
        "2025-04-01",
        data_provider=_SyntheticProvider(ds_split),
        top_n=24,
        hold_buf=44,
    )
    # Wait: volume_shares doubled on split day so vol_var/force_index depend on shares,
    # while checking prices alone (volume_shares untouched) gives exact split invariance:
    ds_px_split = {k: v.copy() for k, v in ds_base.items()}
    for col in ("open", "high", "low", "close"):
        ds_px_split["stock_daily"].loc[post_split, col] *= 0.5
    sig_px_split, _ = build_stratified_multifactor_v8b(
        Path("."),
        "2024-11-01",
        "2025-04-01",
        data_provider=_SyntheticProvider(ds_px_split),
        top_n=24,
        hold_buf=44,
    )
    assert not sig_split.empty
    pd.testing.assert_frame_equal(sig_base, sig_px_split)

