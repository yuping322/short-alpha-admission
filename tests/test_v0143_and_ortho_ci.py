"""End-to-end tests for:
1. ``live_ortho_hybrid_v0143`` profile (v0.1.42 slim4 core + Engine 8 + C2_GapGuard, 90% deployed)
2. ``LocalTushareProvider`` orthogonal data wiring (C2 closes/opens/SPY/VIX + Engine 8 events)
3. ``run_c2_premarket_gapguard.evaluate_c2_premarket`` decision states
4. GitHub Actions workflow YAML validity (daily_paper_v0141_b, daily_paper_v0143, c2_premarket_gapguard)
"""
from __future__ import annotations

from pathlib import Path
import sys
import numpy as np
import pandas as pd
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CARDS_DIR = PROJECT_ROOT / "extensions/src/short_alpha_admission_extensions/resources/strategy_cards"
if str(PROJECT_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from run_c2_premarket_gapguard import evaluate_c2_premarket, render_markdown
from short_alpha_admission.config import config_sha256
from short_alpha_admission_extensions.etf.overnight_c2_data import (
    c2_inputs_dir,
    engine8_events_path,
    refresh_orthogonal_inputs,
)
from short_alpha_admission_extensions.config import ConfigCatalog
from short_alpha_admission_extensions.data_sources.local_tushare import LocalTushareProvider
from short_alpha_admission_extensions.registry import build_registry
from short_alpha_admission_extensions.strategies.etf_us_overnight_panic_c2 import (
    build_etf_us_overnight_panic_c2,
)
from short_alpha_admission_extensions.strategies.idx_rebal_semiannual import (
    build_idx_rebal_semiannual,
)


def test_v0143_profile_registered_budgeted_and_isolated() -> None:
    pids = set(ConfigCatalog.profile_ids())
    assert "live_ortho_hybrid_v0143" in pids

    reg = build_registry(PROJECT_ROOT)
    cfg = ConfigCatalog.run_config("live_ortho_hybrid_v0143", project_root=PROJECT_ROOT)
    active = {a.strategy_id: float(a.allocation) for a in cfg.allocations if a.allocation > 0}

    assert active == {
        "zz1800_div_lowto_capwt_30d_v1": 0.25,
        "etf_us_overnight_panic_c2_v1": 0.20,
        "csi300_low_beta_buf_v1": 0.15,
        "l3a_div_roe_trend_buf_v1": 0.15,
        "idx_rebal_semiannual_v1": 0.10,
        "sniper_panic_pcr_breadth_v1": 0.05,
    }
    assert abs(sum(active.values()) - 0.90) < 1e-9

    for sid, w in active.items():
        assert sid in reg
        card = yaml.safe_load((CARDS_DIR / f"{sid}.yaml").read_text(encoding="utf-8")) or {}
        max_w = float((card.get("allocation_limits") or card.get("limits") or {}).get("max_portfolio_weight", card.get("max_portfolio_weight", 0.25)))
        assert w <= max_w + 1e-9

    # Ensure unique hashes across 40, 41-A, 41-B, 42, 43
    hashes = {
        config_sha256(ConfigCatalog.run_config(pid, project_root=PROJECT_ROOT))
        for pid in (
            "live_pure_equity_v0140",
            "live_pure_equity_v0141_e8",
            "live_ortho_hybrid_v0141",
            "live_pure_equity_v0142",
            "live_ortho_hybrid_v0143",
        )
    }
    assert len(hashes) == 5


def test_local_tushare_provider_wires_c2_and_engine8(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    c2_dir = c2_inputs_dir(data_root)
    c2_dir.mkdir(parents=True, exist_ok=True)

    # Synthetic 15 business days with a US panic on day 10 (SPY -3.0%)
    dates = pd.bdate_range("2026-01-05", periods=15)
    etf_closes = pd.DataFrame({
        "trade_date": dates,
        "159915.SZ": np.linspace(2.00, 2.14, len(dates)),
        "511260.SH": np.linspace(130.0, 131.4, len(dates)),
        "511360.SH": np.linspace(110.0, 110.14, len(dates)),
    })
    etf_opens = etf_closes.copy()
    # Slight negative gap (-0.5%) on day 11 so GapGuard passes (<= +1.0%)
    etf_opens.loc[11, "159915.SZ"] = float(etf_closes.loc[10, "159915.SZ"]) * 0.995

    spy_vals = np.full(len(dates), 500.0)
    spy_vals[10:] = 485.0  # -3.0% drop on dates[10]
    vix_vals = np.full(len(dates), 15.0)
    vix_vals[10] = 19.0
    us_macro = pd.DataFrame({"trade_date": dates, "SPY": spy_vals, "VIX": vix_vals})

    etf_closes.to_parquet(c2_dir / "etf_closes.parquet", index=False)
    etf_opens.to_parquet(c2_dir / "etf_opens.parquet", index=False)
    us_macro.to_parquet(c2_dir / "us_macro.parquet", index=False)

    # Synthetic Engine 8 CSV in historical format (index, code, ann_date, pre20_ret, unbuyable)
    ev_path = engine8_events_path(data_root)
    ev_df = pd.DataFrame([
        {"index": "000852", "code": "300750", "ann_date": "2026-06-01", "pre20_ret": 0.02, "adv20_cny": 100_000_000.0, "unbuyable": False},
        {"index": "000300", "code": "600519", "ann_date": "2026-06-01", "pre20_ret": -0.05, "adv20_cny": 100_000_000.0, "unbuyable": False},
        {"index": "000300", "code": "601318", "ann_date": "2026-06-01", "pre20_ret": 0.12, "adv20_cny": 100_000_000.0, "unbuyable": False},
    ])
    ev_df.to_csv(ev_path, index=False)

    provider = LocalTushareProvider(tmp_path)

    c2_sigs, _ = build_etf_us_overnight_panic_c2(
        PROJECT_ROOT, "2026-01-05", "2026-01-30", data_provider=provider, cash_park_mode="trend_ma60"
    )
    assert not c2_sigs.empty, "C2 must emit non-empty signal via LocalTushareProvider"
    assert (c2_sigs["stock_code"] == "159915.SZ").all()

    e8_sigs, _ = build_idx_rebal_semiannual(
        PROJECT_ROOT, "2026-05-15", "2026-06-30", data_provider=provider
    )
    assert not e8_sigs.empty, "Engine 8 must emit non-empty signals via LocalTushareProvider"
    assert "300750.SZ" in set(e8_sigs["stock_code"])
    assert "600519.SH" in set(e8_sigs["stock_code"])

    # Verify refresh_orthogonal_inputs status reporting (offline cached mode)
    st_pure = refresh_orthogonal_inputs(data_root, roster=["csi300_low_beta_buf_v1"], trade_date="2026-06-01", refresh=False)
    assert st_pure["c2_status"] == "NOT_USED" and st_pure["engine8_status"] == "NOT_USED"

    st_hyb = refresh_orthogonal_inputs(
        data_root,
        roster=["etf_us_overnight_panic_c2_v1", "idx_rebal_semiannual_v1"],
        trade_date="2026-06-01",
        refresh=False,
    )
    assert st_hyb["c2_status"] == "CACHED"
    assert st_hyb["engine8_status"] == "READY(3_rows)"


def test_c2_premarket_gapguard_all_decision_branches() -> None:
    us_dates = pd.bdate_range("2026-03-01", periods=65)
    bond_up = pd.Series(np.linspace(128.0, 134.0, len(us_dates)), index=us_dates)
    bond_dn = pd.Series(np.linspace(134.0, 128.0, len(us_dates)), index=us_dates)
    calm_spy = pd.Series(np.full(len(us_dates), 500.0), index=us_dates)
    calm_vix = pd.Series(np.full(len(us_dates), 16.0), index=us_dates)

    panic_spy = calm_spy.copy()
    panic_spy.iloc[-1] = 487.0  # -2.6%

    trade_date = str((us_dates[-1] + pd.Timedelta(days=1)).date())

    # 1. Calm + 511260 > MA60 -> PARK_511260
    r1 = evaluate_c2_premarket(trade_date=trade_date, spy_series=calm_spy, vix_series=calm_vix, bond_511260_close=bond_up)
    assert r1["action"] == "PARK_511260" and r1["target_etf"] == "511260.SH"

    # 2. Calm + 511260 <= MA60 -> PARK_511360
    r2 = evaluate_c2_premarket(trade_date=trade_date, spy_series=calm_spy, vix_series=calm_vix, bond_511260_close=bond_dn)
    assert r2["action"] == "PARK_511360" and r2["target_etf"] == "511360.SH"

    # 3. Panic + gap -0.4% (<= +1.0%) -> BUY_159915
    r3 = evaluate_c2_premarket(
        trade_date=trade_date, spy_series=panic_spy, vix_series=calm_vix, bond_511260_close=bond_up,
        etf_159915_open=1.992, etf_159915_prev_close=2.000,
    )
    assert r3["action"] == "BUY_159915" and r3["target_etf"] == "159915.SZ"
    assert "BUY_159915" in render_markdown(r3)

    # 4. Panic + gap +1.8% (> +1.0%) -> SKIP_GAP_GUARD
    r4 = evaluate_c2_premarket(
        trade_date=trade_date, spy_series=panic_spy, vix_series=calm_vix, bond_511260_close=bond_up,
        etf_159915_open=2.036, etf_159915_prev_close=2.000,
    )
    assert r4["action"] == "SKIP_GAP_GUARD" and r4["target_etf"] == "511260.SH"

    # 5. Panic + missing 09:25 open -> PENDING_0925_OPEN
    r5 = evaluate_c2_premarket(trade_date=trade_date, spy_series=panic_spy, vix_series=calm_vix, bond_511260_close=bond_up)
    assert r5["action"] == "PENDING_0925_OPEN"


def test_new_github_workflows_are_valid_yaml() -> None:
    wf_dir = PROJECT_ROOT / ".github" / "workflows"
    expected = {
        "daily_paper_v0141_b.yml": "live_ortho_hybrid_v0141",
        "daily_paper_v0143.yml": "live_ortho_hybrid_v0143",
        "c2_premarket_gapguard.yml": None,
    }
    for fname, profile in expected.items():
        path = wf_dir / fname
        assert path.is_file(), f"Missing workflow {fname}"
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(doc, dict) and "jobs" in doc
        if profile is not None:
            job = next(iter(doc["jobs"].values()))
            env = job.get("env") or {}
            params = job.get("with") or {}
            assert (env.get("PROFILE") or params.get("profile")) == profile
            assert (env.get("BOOK") or params.get("book")) == profile


def test_source_health_passes_for_c2_and_engine8_on_regular_trade_date(tmp_path: Path) -> None:
    """Regression test: verify_release/source_health must NOT return BLOCK for C2 or sparse Engine 8."""
    from short_alpha_admission.data.health import source_health
    from short_alpha_admission.config.card_loader import load_card

    data_root = tmp_path / "data"
    c2_dir = c2_inputs_dir(data_root)
    c2_dir.mkdir(parents=True, exist_ok=True)

    # A-share trade date 2026-12-18; latest US close is T-1 = 2026-12-17
    dates = pd.bdate_range("2026-12-01", "2026-12-18")
    pd.DataFrame({
        "trade_date": dates,
        "159915.SZ": np.linspace(2.3, 2.4, len(dates)),
        "511260.SH": np.linspace(136.0, 137.1, len(dates)),
        "511360.SH": np.linspace(110.0, 110.2, len(dates)),
    }).to_parquet(c2_dir / "etf_closes.parquet", index=False)

    us_dates = pd.bdate_range("2026-12-01", "2026-12-17")
    pd.DataFrame({
        "trade_date": us_dates,
        "SPY": np.linspace(590.0, 600.0, len(us_dates)),
        "VIX": np.linspace(14.0, 15.0, len(us_dates)),
    }).to_parquet(c2_dir / "us_macro.parquet", index=False)

    provider = LocalTushareProvider(tmp_path)
    c2_card = load_card(CARDS_DIR / "etf_us_overnight_panic_c2_v1.yaml")
    e8_card = load_card(CARDS_DIR / "idx_rebal_semiannual_v1.yaml")

    health = source_health(provider, [c2_card, e8_card], "2026-12-18", event_missing_status="WARN")
    ortho_rows = health[health["dataset_id"].isin({
        "etf_daily", "us_spy_daily_pit", "cboe_vix_daily_pit", "index_rebalance_announcements_pit",
    })]
    assert len(ortho_rows) == 4
    assert not ortho_rows["status"].eq("BLOCK").any(), f"Unexpected BLOCK in orthogonal health: {ortho_rows.to_dict()}"
    # C2 datasets must PASS; sparse Engine 8 on a non-announcement day must WARN (not BLOCK)
    by_ds = dict(zip(ortho_rows["dataset_id"], ortho_rows["status"]))
    assert by_ds["etf_daily"] == "PASS"
    assert by_ds["us_spy_daily_pit"] == "PASS"
    assert by_ds["cboe_vix_daily_pit"] == "PASS"
    assert by_ds["index_rebalance_announcements_pit"] == "WARN"

    # Also verify snapshot_sources() (second gate inside verify_release) emits zero BLOCK
    from short_alpha_admission.data.catalog import snapshot_sources
    snaps = snapshot_sources(tmp_path, [c2_card, e8_card], "2026-12-18", "2026-12-18", provider=provider)
    ortho_snaps = {s.logical_name: s for s in snaps if s.logical_name in {
        "etf_daily", "us_spy_daily_pit", "cboe_vix_daily_pit", "index_rebalance_announcements_pit",
    }}
    assert len(ortho_snaps) == 4
    for name, snap in ortho_snaps.items():
        assert snap.status != "BLOCK", f"snapshot_sources unexpectedly blocked {name}: {snap.issues}"


def test_c2_missing_data_cannot_report_calm():
    dates = pd.bdate_range("2026-02-01", periods=65)
    series = pd.Series(100.0, index=dates)
    result = evaluate_c2_premarket(
        trade_date=str((dates[-1] + pd.Timedelta(days=1)).date()),
        spy_series=series, vix_series=series.iloc[:-1], bond_511260_close=series,
    )
    assert result["action"] == "DATA_UNAVAILABLE"
    assert result["target_etf"] is None


def test_c2_manual_replay_filters_subsequent_prices_and_skips_live_quote(tmp_path, monkeypatch):
    import json
    import run_c2_premarket_gapguard as c2

    dates = pd.bdate_range("2025-01-01", periods=70)
    day = dates[-3].date().isoformat()
    frame = pd.DataFrame({"trade_date": dates, "open": 100.0, "close": 100.0})
    frame.loc[66, "close"] = 95.0
    frame.loc[67, "open"] = 95.5
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(c2, "_fetch_yahoo_ohlc", lambda *a, **kw: frame)
    monkeypatch.setattr(c2, "_fetch_realtime_159915_quote", lambda *a: 1 / 0)
    output = tmp_path / "review.json"
    assert c2.main(["--date", day, "--output-json", str(output)]) == 0
    data = json.loads(output.read_text())
    assert data["review_only"] and data["etf_159915_open"] == 95.5
    assert data["etf_159915_prev_close"] == 95.0
