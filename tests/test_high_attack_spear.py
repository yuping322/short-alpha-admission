"""Unit & strict PIT causality tests for High-Attack Spear strategies (Phase 3 SAA Extension)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission_extensions.registry import build_registry
from short_alpha_admission_extensions.strategies.high_attack_spear import (
    SPEAR1_ID,
    SPEAR3_ID,
    compute_spear_factor_panels,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _make_synthetic_daily(*, n_stocks: int = 24, n_days: int = 160, perturb_after: str | None = None) -> tuple[pd.DataFrame, dict[str, str]]:
    dates = pd.bdate_range("2024-06-03", periods=n_days)
    codes = [f"{300001 + i:06d}.SZ" if i < 12 else f"{600001 + i:06d}.SH" for i in range(n_stocks)]
    inds = ["Tech", "Semi", "Bio", "Auto", "Mach", "Chem"]
    ind_map = {c: inds[i % len(inds)] for i, c in enumerate(codes)}
    rng = np.random.default_rng(20261221)

    rows = []
    for idx, code in enumerate(codes):
        drift = 0.0022 if idx < 8 else (-0.0005 if idx >= 18 else 0.0005)
        px = 20.0 * np.cumprod(1.0 + drift + rng.normal(0.0, 0.012, size=n_days))
        for d_i, dt in enumerate(dates):
            d_str = dt.strftime("%Y-%m-%d")
            c_val = float(px[d_i])
            sales_yoy = 60.0 if idx < 8 else (25.0 if idx < 16 else 5.0)
            ps_val = 2.0 if idx < 8 else 8.0
            turn_val = 1.5 if idx < 8 else 3.0
            if perturb_after is not None and d_str > perturb_after:
                c_val *= 3.0 if idx >= 16 else 0.3
                sales_yoy = 200.0 if idx >= 16 else -20.0
            rows.append(
                {
                    "trade_date": dt,
                    "stock_code": code,
                    "adj_close": c_val,
                    "adj_high": c_val * 1.015,
                    "amount": 80_000_000.0,
                    "ps_ttm": ps_val,
                    "circ_mv": 5e9 + idx * 1e9,
                    "turnover_rate_f_pct": turn_val,
                    "q_sales_yoy": sales_yoy,
                    "d_np_yoy": 15.0 if idx < 12 else -5.0,
                    "q_roe": 8.0 if idx < 12 else 1.0,
                }
            )
    return pd.DataFrame(rows), ind_map


def test_spear_scores_strictly_causal_under_future_perturbation():
    cutoff = "2024-12-10"
    df_clean, ind_map = _make_synthetic_daily()
    df_pert, _ = _make_synthetic_daily(perturb_after=cutoff)

    p_clean = compute_spear_factor_panels(df_clean, industry_map=ind_map)
    p_pert = compute_spear_factor_panels(df_pert, industry_map=ind_map)

    for key in ("spear1_score", "spear3_score"):
        pre_clean = p_clean[key].loc[:cutoff]
        pre_pert = p_pert[key].loc[:cutoff]
        pd.testing.assert_frame_equal(pre_clean, pre_pert, check_exact=False, rtol=1e-12, atol=1e-12)


def test_spear_ranks_growth_leaders_above_laggards():
    df, ind_map = _make_synthetic_daily()
    panels = compute_spear_factor_panels(df, industry_map=ind_map)
    last_s1 = panels["spear1_score"].iloc[-1].dropna()
    last_s3 = panels["spear3_score"].iloc[-1].dropna()
    assert len(last_s1) >= 6
    assert len(last_s3) >= 6
    # Growth leaders (first 8 stocks) must dominate top-5
    top5_s1 = set(last_s1.nlargest(5).index)
    leaders = {f"{300001 + i:06d}.SZ" for i in range(8)}
    assert len(top5_s1 & leaders) >= 4


def test_spear3_seasonal_pead_boost_only_triggers_in_filing_months():
    df, ind_map = _make_synthetic_daily()
    dates = sorted(df["trade_date"].unique())
    codes = sorted(df["stock_code"].unique())
    pead_wide = pd.DataFrame(1.0, index=dates, columns=codes)

    p_no = compute_spear_factor_panels(df, industry_map=ind_map, pead_active_wide=None)
    p_yes = compute_spear_factor_panels(df, industry_map=ind_map, pead_active_wide=pead_wide)

    diff = (p_yes["spear3_score"] - p_no["spear3_score"]).dropna(how="all")
    oct_dates = [d for d in diff.index if pd.Timestamp(d).month == 10]
    nov_dates = [d for d in diff.index if pd.Timestamp(d).month == 11]
    assert oct_dates and nov_dates
    assert np.isclose(diff.loc[oct_dates[-1]].dropna().mean(), 0.20, atol=1e-6)
    assert np.isclose(diff.loc[nov_dates[-1]].dropna().mean(), 0.0, atol=1e-6)


def test_spear_strategies_registered_in_saa_registry():
    reg = build_registry(PROJECT_ROOT)
    for sid in (SPEAR1_ID, SPEAR3_ID):
        assert sid in reg, f"{sid} missing from SAA registry"
        spec = reg[sid]
        assert spec.card_path.exists(), f"Missing card YAML: {spec.card_path}"
        assert callable(spec.builder)


def test_spear4_and_spear5_registered_and_pit_causal() -> None:
    from pathlib import Path
    from short_alpha_admission_extensions.registry import build_registry
    from short_alpha_admission_extensions.strategies.high_attack_spear import (
        SPEAR4_ID,
        SPEAR5_ID,
        compute_spear_factor_panels,
    )

    reg = build_registry(Path(__file__).resolve().parents[1])
    assert SPEAR4_ID in reg
    assert SPEAR5_ID in reg

    rng = np.random.default_rng(7)
    dates = pd.bdate_range("2025-01-02", periods=180)
    syms = [f"{600000 + i:06d}.SH" for i in range(15)]
    rows = []
    for j, s in enumerate(syms):
        rets = rng.normal(0.002, 0.02, size=len(dates))
        close = 10.0 * np.exp(np.cumsum(rets))
        open_ = close * (1.0 - rng.normal(0.0, 0.005, size=len(dates)))
        open_[140] = close[139] * 1.04
        close[140] = open_[140] * 1.02
        high = np.maximum(open_, close) * 1.015
        low = np.minimum(open_, close) * 0.99
        for i, d in enumerate(dates):
            rows.append({
                "trade_date": d,
                "stock_code": s,
                "adj_open": open_[i],
                "adj_high": high[i],
                "adj_low": low[i],
                "adj_close": close[i],
                "amount": 6e7,
                "circ_mv": 1e10 * (1 + j * 0.2),
                "ps_ttm": 2.5,
                "turnover_rate_f_pct": 2.0,
                "q_sales_yoy": 35.0,
                "d_np_yoy": 10.0,
                "q_roe": 6.0,
                "repurchase_amount": 5e7 if i == 135 else 0.0,
            })
    daily = pd.DataFrame(rows)
    res_full = compute_spear_factor_panels(daily)
    assert res_full["spear4_score"].notna().sum().sum() > 0
    assert res_full["spear5_score"].notna().sum().sum() > 0

    cut_dt = dates[150]
    daily_pert = daily.copy()
    mask_fut = daily_pert["trade_date"] > cut_dt
    daily_pert.loc[mask_fut, ["adj_open", "adj_high", "adj_low", "adj_close", "repurchase_amount"]] *= 5.0
    res_pert = compute_spear_factor_panels(daily_pert)
    for k in ("spear4_score", "spear5_score"):
        pd.testing.assert_frame_equal(
            res_full[k].loc[:cut_dt],
            res_pert[k].loc[:cut_dt],
            check_exact=False,
            rtol=0.0,
            atol=1e-12,
        )


def test_repurchase_refresh_normalize_validate_and_local_provider(tmp_path):
    """End-to-end verification of the PIT repurchase dataset contract, refresh, and LocalTushareProvider."""
    from short_alpha_admission.market_data import DataRequest
    from short_alpha_admission.market_data.contracts import contract_for, validate_contract
    from short_alpha_admission_extensions.data_sources.local_tushare import LocalTushareProvider
    from short_alpha_admission_extensions.data_sources.refresh_normalize import normalize
    from short_alpha_admission_extensions.data_sources.refresh_publish import publish_dataset
    from short_alpha_admission_extensions.data_sources.refresh_validate import validate

    contract = contract_for("repurchase")
    assert contract.dataset_id == "repurchase"
    assert contract_for("event.repurchase").dataset_id == "repurchase"

    # 1. Normalize raw Tushare payload (duplicate same-day filings aggregated; non-A-share dropped)
    raw = pd.DataFrame([
        {"ts_code": "300001.SZ", "ann_date": "20261218", "amount": 50_000_000.0, "proc": "实施"},
        {"ts_code": "300001.SZ", "ann_date": "20261218", "amount": 25_000_000.0, "proc": "完成"},
        {"ts_code": "600001.SH", "ann_date": "20261218", "amount": 100_000_000.0, "proc": "预案"},
        {"ts_code": "00700.HK", "ann_date": "20261218", "amount": 999_000_000.0, "proc": "完成"},
    ])
    norm = normalize("repurchase", raw)
    assert len(norm) == 2
    validate_contract(norm, contract, "test_repurchase")
    s1_amt = float(norm.loc[norm["stock_code"] == "sz.300001", "repurchase_amount"].iloc[0])
    assert s1_amt == 75_000_000.0

    val_ok = validate("repurchase", norm, "2026-12-18")
    assert val_ok.status == "PASS"

    # 2. Empty event day yields WARN (never BLOCK) and publishes a tombstone parquet
    empty_norm = normalize("repurchase", pd.DataFrame())
    val_empty = validate("repurchase", empty_norm, "2026-12-19")
    assert val_empty.status == "WARN"
    assert val_empty.reason == "confirmed_no_event_rows"

    # 3. Publish overlays & verify LocalTushareProvider reads base + overlay and respects tombstone
    data_root = tmp_path / "data"
    base_dir = data_root / "tushare" / "repurchase"
    base_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([
        {"ts_code": "300002.SZ", "ann_date": "20261217", "amount": 30_000_000.0, "proc": "实施"},
        {"ts_code": "300002.SZ", "ann_date": "20261219", "amount": 99_000_000.0, "proc": "实施"},
    ]).to_parquet(base_dir / "repurchase.parquet", index=False)

    publish_dataset(data_root, "repurchase", norm, trade_date="2026-12-18")
    publish_dataset(data_root, "repurchase", empty_norm, trade_date="2026-12-19")

    provider = LocalTushareProvider(tmp_path)
    loaded = provider.read("repurchase", DataRequest.build(start="2026-12-17", end="2026-12-19"))
    assert set(loaded["trade_date"].dt.strftime("%Y-%m-%d")) == {"2026-12-17", "2026-12-18"}
    assert "2026-12-19" not in set(loaded["trade_date"].dt.strftime("%Y-%m-%d"))
    assert float(loaded.loc[loaded["stock_code"] == "sz.300001", "repurchase_amount"].iloc[0]) == 75_000_000.0


def test_spear_builders_use_canonical_provider_read_and_pit_fina():
    """Verify high_attack_spear builders call provider.read(...) directly (never get_data) and enforce PIT fina_indicator."""
    from short_alpha_admission_extensions.strategies.high_attack_spear import (
        build_spear_ps_mainline_attack,
        build_spear_repurchase_mom,
        build_spear_unclosed_gap,
    )

    dates = pd.bdate_range("2025-01-02", periods=190)
    codes = [f"sz.{300001 + i:06d}" if i < 12 else f"sh.{600001 + i:06d}" for i in range(20)]
    inds = ["电子", "半导体", "医药", "汽车", "机械"]
    rng = np.random.default_rng(42)

    daily_rows, basic_rows, ind_rows, fina_rows, rep_rows = [], [], [], [], []
    for idx, code in enumerate(codes):
        drift = 0.003 if idx < 10 else 0.0002
        px = 20.0 * np.cumprod(1.0 + drift + rng.normal(0.0, 0.01, size=len(dates)))
        if idx < 8:
            px[len(dates) - 32:] *= 1.05
        for d_i, dt in enumerate(dates):
            c = float(px[d_i])
            o = float(px[d_i - 1]) * 1.03 if (idx < 8 and d_i == len(dates) - 32) else c * 0.995
            h = max(o, c) * 1.01
            lo = min(o, c) * 0.995
            daily_rows.append({
                "stock_code": code, "trade_date": dt,
                "open": o, "high": h, "low": lo, "close": c,
                "adj_open": o, "adj_high": h, "adj_low": lo, "adj_close": c,
                "volume": 5_000_000.0, "amount": 100_000_000.0,
            })
            basic_rows.append({
                "stock_code": code, "trade_date": dt,
                "ps_ttm": 2.0 if idx < 10 else 12.0,
                "circ_mv_cny": 8e9 + idx * 1e9,
                "turnover_rate_f_pct": 1.8,
            })
            ind_rows.append({"stock_code": code, "trade_date": dt, "industry_l2": inds[idx % len(inds)]})
        # Quarterly PIT fina_indicator (two historical announcements + one future announcement that must not leak)
        fina_rows.append({
            "stock_code": code, "pub_date": pd.Timestamp("2025-04-20"), "stat_date": pd.Timestamp("2025-03-31"),
            "q_sales_yoy": 40.0 if idx < 10 else 5.0, "netprofit_yoy": 20.0, "roe_waa": 10.0,
        })
        fina_rows.append({
            "stock_code": code, "pub_date": pd.Timestamp("2025-08-20"), "stat_date": pd.Timestamp("2025-06-30"),
            "q_sales_yoy": 55.0 if idx < 10 else 4.0, "netprofit_yoy": 35.0 if idx < 10 else 5.0, "roe_waa": 12.0,
        })
        if idx < 10:
            rep_rows.append({
                "stock_code": code, "trade_date": dates[-25],
                "repurchase_amount": 200_000_000.0, "proc": "实施",
            })

    datasets_map = {
        "stock_daily": pd.DataFrame(daily_rows),
        "daily_basic": pd.DataFrame(basic_rows),
        "industry_pit": pd.DataFrame(ind_rows),
        "fina_indicator": pd.DataFrame(fina_rows),
        "repurchase": pd.DataFrame(rep_rows),
        "stock_basic": pd.DataFrame([{"stock_code": c, "list_date": pd.Timestamp("2018-01-01"), "industry": inds[i % len(inds)]} for i, c in enumerate(codes)]),
        "stk_limit": pd.DataFrame(),
        "st_flags_pit": pd.DataFrame(),
    }

    class _StrictReadProvider:
        def __init__(self):
            self.called: list[str] = []

        def read(self, dataset_id: str, request):
            self.called.append(dataset_id)
            return datasets_map.get(dataset_id, pd.DataFrame()).copy()

        def universe_history(self, pool, start, end):
            raise AssertionError("All-A does not have a CSI membership table")

        def universe(self, pool: str, as_of=None):
            raise AssertionError("Do not substitute a static stock universe")

        def known_at(self, dataset_ids, trade_dates):
            return pd.Series(pd.Timestamp("2025-09-25 18:00:00"), index=trade_dates.index)

    prov = _StrictReadProvider()
    start_str = dates[-20].strftime("%Y-%m-%d")
    end_str = dates[-1].strftime("%Y-%m-%d")

    sig1, meta1 = build_spear_ps_mainline_attack(PROJECT_ROOT, start=start_str, end=end_str, provider=prov)
    assert not sig1.empty
    assert meta1.attrs["data_diagnostics"]["rev_growth_col"] == "q_sales_yoy"
    assert meta1.attrs["data_diagnostics"]["daily_basic_rows"] > 0
    assert "fina_indicator" in prov.called and "industry_pit" in prov.called
    assert (sig1["entry_model"] == "next_open").all()

    sig4, meta4 = build_spear_repurchase_mom(PROJECT_ROOT, start=start_str, end=end_str, provider=prov)
    assert not sig4.empty
    assert meta4.attrs["data_diagnostics"]["repurchase_rows"] == 10
    assert "repurchase" in prov.called

    sig5, _ = build_spear_unclosed_gap(PROJECT_ROOT, start=start_str, end=end_str, provider=prov)
    assert not sig5.empty

    # Exercise the actual paper controller protocol, not just keyword-only research calls.
    from short_alpha_admission_extensions.strategies.high_attack_spear import SPECS
    registry = build_registry(PROJECT_ROOT)
    for sid, direct, _ in SPECS:
        actual, observations = registry[sid].builder(
            PROJECT_ROOT, start_str, end_str, data_provider=prov,
        )
        expected, _ = direct(PROJECT_ROOT, start=start_str, end=end_str, provider=prov)
        pd.testing.assert_frame_equal(actual, expected)
        assert isinstance(observations, pd.DataFrame)


def test_live_spear_v0200_profile_contract_and_card_caps():
    from short_alpha_admission.config.card_loader import load_card
    from short_alpha_admission_extensions.config import ConfigCatalog

    assert "live_spear_v0200" in ConfigCatalog.profile_ids()
    cfg = ConfigCatalog.run_config("live_spear_v0200", project_root=PROJECT_ROOT)
    active = {s.strategy_id: float(s.allocation) for s in cfg.allocations if float(s.allocation) > 0}
    assert active == {
        "spear_ps_mainline_attack_v1": 0.40,
        "spear_repurchase_mom_v1": 0.40,
        "spear_unclosed_gap_v1": 0.20,
    }
    assert abs(sum(active.values()) - 1.0) < 1e-9
    assert cfg.portfolio_risk.max_total_weight == 1.0
    assert cfg.portfolio_risk.max_industry_weight == 0.40
    cards_dir = PROJECT_ROOT / "extensions/src/short_alpha_admission_extensions/resources/strategy_cards"
    for sid, weight in active.items():
        card = load_card(cards_dir / f"{sid}.yaml")
        assert card.max_portfolio_weight is not None and weight <= card.max_portfolio_weight
    rep_card = load_card(cards_dir / "spear_repurchase_mom_v1.yaml")
    assert any(src.get("logical_name") == "repurchase" for src in rep_card.data_sources)


def test_spear6_and_spear7_registered_and_pit_causal() -> None:
    from short_alpha_admission_extensions.strategies.high_attack_spear import (
        SPEAR6_ID,
        SPEAR7_ID,
        compute_spear_factor_panels,
    )

    reg = build_registry(PROJECT_ROOT)
    for sid in (SPEAR6_ID, SPEAR7_ID):
        assert sid in reg
        assert reg[sid].card_path.exists()
        assert callable(reg[sid].builder)

    rng = np.random.default_rng(19)
    dates = pd.bdate_range("2025-01-02", periods=160)
    syms = [f"{600000 + i:06d}.SH" for i in range(12)]
    rows = []
    for j, s in enumerate(syms):
        close = 10.0 * np.exp(np.cumsum(rng.normal(0.0005, 0.02, size=len(dates))))
        for i, d in enumerate(dates):
            rows.append({
                "trade_date": d,
                "stock_code": s,
                "adj_close": close[i],
                "adj_high": close[i] * 1.01,
                "adj_open": close[i] * 0.995,
                "adj_low": close[i] * 0.99,
                "amount": 60_000_000.0,
                "ps_ttm": 1.2 + 0.4 * j,
                "pe_ttm": 12.0 + 3.0 * j,
                "circ_mv": 3e9 + 5e8 * j,
                "turnover_rate_f_pct": 2.0 + 0.1 * j,
                "q_sales_yoy": 15.0 + 2.0 * j,
                "np_yoy": 20.0 + 3.0 * j,
                "d_np_yoy": 5.0 + 1.5 * j,
                "repurchase_amount": 2e7 if (i == 100 and j < 8) else 0.0,
            })
    df = pd.DataFrame(rows)
    base = compute_spear_factor_panels(df)
    cutoff = dates[130]
    mutated = df.copy()
    mutated.loc[mutated["trade_date"] > cutoff, ["adj_close", "ps_ttm", "pe_ttm", "np_yoy", "d_np_yoy", "repurchase_amount"]] *= 1.5
    after = compute_spear_factor_panels(mutated)
    for key in ("spear6_score", "spear7_score"):
        assert base[key].loc[cutoff].notna().sum() >= 6
        pd.testing.assert_frame_equal(base[key].loc[:cutoff], after[key].loc[:cutoff])


def test_live_spear_v0300_profile_contract_and_card_caps() -> None:
    from short_alpha_admission.config.card_loader import load_card
    from short_alpha_admission_extensions.config import ConfigCatalog

    assert "live_spear_v0300" in ConfigCatalog.profile_ids()
    cfg = ConfigCatalog.run_config("live_spear_v0300", project_root=PROJECT_ROOT)
    active = {s.strategy_id: float(s.allocation) for s in cfg.allocations if float(s.allocation) > 0}
    assert active == {
        "spear_small_repurchase_val_rev_v1": 0.50,
        "spear_small_earnings_catalyst_v1": 0.50,
    }
    assert abs(sum(active.values()) - 1.0) < 1e-9
    assert cfg.primary_scenario.startswith("next_open")
    assert any(s.entry_model == "next_open" for s in cfg.scenarios)
    assert cfg.portfolio_risk.max_total_weight == 1.0
    assert cfg.portfolio_risk.max_industry_weight == 0.40
    cards_dir = PROJECT_ROOT / "extensions/src/short_alpha_admission_extensions/resources/strategy_cards"
    for sid, weight in active.items():
        card = load_card(cards_dir / f"{sid}.yaml")
        assert card.max_portfolio_weight is not None and weight <= card.max_portfolio_weight
    rep_card = load_card(cards_dir / "spear_small_repurchase_val_rev_v1.yaml")
    assert any(src.get("logical_name") == "repurchase" for src in rep_card.data_sources)


def test_batch5_spear_mainline_follower_registered_causal_and_shadow() -> None:
    from short_alpha_admission.config.card_loader import load_card
    from short_alpha_admission_extensions.config import ConfigCatalog
    from short_alpha_admission_extensions.registry import build_registry
    from short_alpha_admission_extensions.strategies.high_attack_spear import (
        SPEAR8_ID,
        compute_spear_factor_panels,
    )

    reg = build_registry(PROJECT_ROOT)
    assert SPEAR8_ID in reg

    card_path = (
        PROJECT_ROOT
        / "extensions/src/short_alpha_admission_extensions/resources/strategy_cards"
        / f"{SPEAR8_ID}.yaml"
    )
    card = load_card(card_path)
    assert card.strategy_id == SPEAR8_ID
    assert card.max_portfolio_weight == 0.50

    import yaml
    assert yaml.safe_load(card_path.read_text(encoding="utf-8"))["status"] == "archived_no_alpha"

    cfg = ConfigCatalog.run_config("live_spear_v0300", project_root=PROJECT_ROOT)
    obs_ids = [s.strategy_id for s in cfg.allocations if float(s.allocation) == 0.0 and getattr(s, "observe_when_zero", False)]
    assert SPEAR8_ID not in obs_ids

    # Strict PIT causality check on synthetic 6-industry panel
    rng = np.random.default_rng(7)
    dates = pd.bdate_range("2025-01-02", periods=160)
    syms = [f"{600000 + i:06d}.SH" for i in range(30)]
    inds = ["电子", "计算机", "电力设备", "医药生物", "机械设备", "汽车"]
    ind_map = {s: inds[i % len(inds)] for i, s in enumerate(syms)}
    rows = []
    for i, s in enumerate(syms):
        drift = 0.004 if (i % len(inds)) == 0 else 0.001
        if i == 0:
            drift = 0.006  # Industry 0 leader
        px = 10.0 * np.exp(np.cumsum(rng.normal(drift, 0.015, size=len(dates))))
        for d, p in zip(dates, px):
            rows.append({
                "trade_date": d.strftime("%Y-%m-%d"),
                "stock_code": s,
                "adj_close": float(p),
                "adj_high": float(p * 1.02),
                "amount_cny": 80_000_000.0,
                "turnover_rate_f_pct": float(1.5 + (i % 5) * 0.4),
                "q_sales_yoy": float(25.0 + (i % 7) * 5.0),
                "circ_mv": 1e10,
                "ps_ttm": 3.0,
            })
    daily = pd.DataFrame(rows)
    base = compute_spear_factor_panels(daily, industry_map=ind_map)
    assert "spear8_score" in base
    cutoff = dates[130].strftime("%Y-%m-%d")
    assert base["spear8_score"].loc[cutoff:].notna().sum().sum() > 0

    pert = daily.copy()
    pert.loc[pert["trade_date"] > cutoff, "adj_close"] *= 3.5
    after = compute_spear_factor_panels(pert, industry_map=ind_map)
    pd.testing.assert_frame_equal(
        base["spear8_score"].loc[:cutoff],
        after["spear8_score"].loc[:cutoff],
    )


def test_spear8_v2_near_leader_outranks_deep_laggard() -> None:
    """v2 hotfix regression: spear8_score promotes near-leaders with active turnover over dead laggards."""
    dates = pd.bdate_range("2025-01-02", periods=140)
    syms = [f"{600000 + i:06d}.SH" for i in range(15)]
    ind_map = {s: f"IND{i // 3}" for i, s in enumerate(syms)}
    rows = []
    for i, s in enumerate(syms):
        if i == 0:
            slope, tr = 0.0065, 2.5
        elif i == 1:
            slope, tr = 0.0055, 2.2  # near-leader, active non-crowded turnover
        elif i == 2:
            slope, tr = 0.0020, 0.8  # deep laggard, dead turnover
        else:
            slope, tr = 0.0002, 3.0
        for t, d in enumerate(dates):
            px = 10.0 * (1.0 + slope * t)
            rows.append({
                "trade_date": d.strftime("%Y-%m-%d"),
                "stock_code": s,
                "adj_close": float(px),
                "adj_high": float(px * 1.01),
                "amount_cny": 80_000_000.0,
                "turnover_rate_f_pct": tr,
                "q_sales_yoy": 30.0,
                "circ_mv": 1e10,
                "ps_ttm": 3.0,
            })
    daily = pd.DataFrame(rows)
    panels = compute_spear_factor_panels(daily, industry_map=ind_map)
    last = panels["spear8_score"].iloc[-1]
    assert np.isfinite(last[syms[1]]) and np.isfinite(last[syms[2]])
    assert last[syms[1]] > last[syms[2]]


def test_pit_financial_balance_and_income_provider_contracts(tmp_path: Path) -> None:
    from short_alpha_admission.market_data import DataRequest
    from short_alpha_admission.market_data.contracts import canonical_dataset_id, contract_for
    from short_alpha_admission_extensions.data_sources.local_tushare import LocalTushareProvider

    assert canonical_dataset_id("pit.financial_balance") == "financial_balance"
    assert canonical_dataset_id("pit.financial_income") == "financial_income"
    assert "inventory" in contract_for("financial_balance").required_columns
    assert "operating_revenue" in contract_for("financial_income").required_columns

    bal_dir = tmp_path / "tushare" / "financial_balance"
    inc_dir = tmp_path / "tushare" / "financial_income"
    bal_dir.mkdir(parents=True)
    inc_dir.mkdir(parents=True)

    pd.DataFrame([
        # Valid 2024Q1
        {"ts_code": "600000.SH", "f_ann_date": "2024-04-20", "end_date": "2024-03-31", "inventories": 100.0, "accounts_receiv": 50.0},
        # Invalid lookahead (pub_date < stat_date) must be dropped
        {"ts_code": "600000.SH", "f_ann_date": "2024-03-01", "end_date": "2024-03-31", "inventories": 999.0, "accounts_receiv": 999.0},
        # Future publication beyond request.end must be filtered out
        {"ts_code": "600000.SH", "f_ann_date": "2025-04-25", "end_date": "2025-03-31", "inventories": 140.0, "accounts_receiv": 45.0},
    ]).to_parquet(bal_dir / "2024.parquet", index=False)

    pd.DataFrame([
        {"ts_code": "600000.SH", "ann_date": "2024-04-20", "end_date": "2024-03-31", "revenue": 1000.0},
        {"ts_code": "600000.SH", "ann_date": "2025-04-25", "end_date": "2025-03-31", "revenue": 1200.0},
    ]).to_parquet(inc_dir / "2024.parquet", index=False)

    prov = LocalTushareProvider(tmp_path)
    bal = prov.read("financial_balance", DataRequest.build(start="2024-01-01", end="2024-12-31"))
    inc = prov.read("pit.financial_income", DataRequest.build(start="2024-01-01", end="2024-12-31"))
    assert len(bal) == 1
    assert float(bal.iloc[0]["inventory"]) == 100.0
    assert float(bal.iloc[0]["accounts_receivable"]) == 50.0
    assert len(inc) == 1
    assert float(inc.iloc[0]["operating_revenue"]) == 1000.0


def test_batch5_spear9_and_spear10_registered_cards_shadow_and_causality() -> None:
    from short_alpha_admission.config.card_loader import load_card
    from short_alpha_admission_extensions.config import ConfigCatalog
    from short_alpha_admission_extensions.registry import build_registry
    from short_alpha_admission_extensions.strategies.high_attack_spear import (
        SPEAR9_ID,
        SPEAR10_ID,
        _merge_pit_balance_income,
        compute_spear_factor_panels,
    )

    reg = build_registry(PROJECT_ROOT)
    assert SPEAR9_ID in reg
    assert SPEAR10_ID in reg

    cards_dir = PROJECT_ROOT / "extensions/src/short_alpha_admission_extensions/resources/strategy_cards"
    for sid in (SPEAR9_ID, SPEAR10_ID):
        card = load_card(cards_dir / f"{sid}.yaml")
        assert card.strategy_id == sid
        assert card.max_portfolio_weight == 0.50
        src_names = {s.get("logical_name") for s in card.data_sources}
        assert "financial_balance" in src_names
        assert "financial_income" in src_names

    import yaml
    assert yaml.safe_load((cards_dir / f"{SPEAR9_ID}.yaml").read_text(encoding="utf-8"))["status"] == "candidate"
    assert yaml.safe_load((cards_dir / f"{SPEAR10_ID}.yaml").read_text(encoding="utf-8"))["status"] == "archived_no_alpha"

    cfg = ConfigCatalog.run_config("live_spear_v0300", project_root=PROJECT_ROOT)
    obs_ids = [s.strategy_id for s in cfg.allocations if float(s.allocation) == 0.0 and getattr(s, "observe_when_zero", False)]
    assert SPEAR9_ID in obs_ids
    assert SPEAR10_ID not in obs_ids

    # Synthetic strict PIT causality check for report-date YoY merge + spear9_score
    rng = np.random.default_rng(19)
    dates = pd.bdate_range("2025-01-02", periods=150)
    syms = [f"{600000 + i:06d}.SH" for i in range(24)]
    inds = ["电子", "计算机", "电力设备", "医药生物", "机械设备", "汽车"]
    ind_map = {s: inds[i % len(inds)] for i, s in enumerate(syms)}

    rows = []
    bal_rows = []
    inc_rows = []
    for i, s in enumerate(syms):
        px = 10.0 * np.exp(np.cumsum(rng.normal(0.003, 0.015, size=len(dates))))
        for d, p in zip(dates, px):
            rows.append({
                "trade_date": d.strftime("%Y-%m-%d"),
                "stock_code": s,
                "adj_close": float(p),
                "adj_high": float(p * 1.02),
                "amount_cny": 80_000_000.0,
                "turnover_rate_f_pct": float(1.5 + (i % 5) * 0.4),
                "q_sales_yoy": float(22.0 + (i % 6) * 4.0),
                "circ_mv": float(5e9 + i * 1e9),
                "ps_ttm": 3.0,
            })
        # Prior year 2024Q1 + current year 2025Q1 published 2025-04-20
        bal_rows.append({"stock_code": s, "pub_date": "2024-04-20", "stat_date": "2024-03-31", "inventory": 100.0, "accounts_receivable": 80.0})
        bal_rows.append({"stock_code": s, "pub_date": "2025-04-20", "stat_date": "2025-03-31", "inventory": 135.0 + i * 2.0, "accounts_receivable": 75.0 - i * 0.5})
        inc_rows.append({"stock_code": s, "pub_date": "2024-04-20", "stat_date": "2024-03-31", "operating_revenue": 1000.0})
        inc_rows.append({"stock_code": s, "pub_date": "2025-04-20", "stat_date": "2025-03-31", "operating_revenue": 1250.0})

    daily = pd.DataFrame(rows)
    bal_df = pd.DataFrame(bal_rows)
    inc_df = pd.DataFrame(inc_rows)
    merged, diag = _merge_pit_balance_income(daily, bal_df, inc_df)
    assert diag["inv_ar_yoy_rows"] == len(syms)
    # Before 2025-04-20, inv_rev_yoy must be NaN (strict PIT, no future leak)
    pre = merged[merged["trade_date"] < pd.Timestamp("2025-04-20")]
    assert pre["inv_rev_yoy"].isna().all()
    post = merged[merged["trade_date"] >= pd.Timestamp("2025-04-20")]
    assert post["inv_rev_yoy"].notna().all()

    p_full = compute_spear_factor_panels(merged, industry_map=ind_map)
    cutoff = dates[110]
    p_trunc = compute_spear_factor_panels(merged[merged["trade_date"] <= cutoff].copy(), industry_map=ind_map)
    assert p_full["spear9_score"].loc[cutoff].notna().sum() >= 6
    pd.testing.assert_frame_equal(p_full["spear9_score"].loc[:cutoff], p_trunc["spear9_score"].loc[:cutoff])
