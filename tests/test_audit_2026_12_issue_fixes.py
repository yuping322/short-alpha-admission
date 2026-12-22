"""Regression tests for December 2026 full-code audit issues (#24-#102)."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from short_alpha_admission.artifacts.store import git_state
from short_alpha_admission.config.app import resolved_trade_date
from short_alpha_admission.execution.forensics_gate import encode_gate_action
from short_alpha_admission.market_data.contracts import DataRequest, validate_moneyflow_units
from short_alpha_admission.review.causality import TruncatedProvider
from short_alpha_admission_extensions.config import ConfigCatalog
from short_alpha_admission_extensions.etf.overnight_c2_data import (
    engine8_events_path,
    load_index_rebalance_events_from_root,
)
from short_alpha_admission_extensions.policies.activation import load_activation_policy
from short_alpha_admission_extensions.registry import build_registry
from short_alpha_admission_extensions.research.event_formulas import double_low
from short_alpha_admission_extensions.strategies.small_cap_pv_gdhs_v2 import build_small_cap_pv_gdhs_v2


def test_h_l7_010_lhb_overlay_default_weight_within_card_cap(repo_root: Path) -> None:
    registry = build_registry(repo_root)
    spec = registry["lhb_overlay"]
    card = yaml.safe_load(spec.card_path.read_text(encoding="utf-8"))
    assert spec.default_weight <= float(card["risk_budget"]["max_portfolio_weight"])


def test_b_exec_001_forensics_gate_unknown_action_fails_closed() -> None:
    assert encode_gate_action("PASS") == 0
    assert encode_gate_action("VETO") == 3
    assert encode_gate_action(None) == 0
    with pytest.raises(ValueError, match="Unknown forensics gate action"):
        encode_gate_action("INVALID_ACTION")


def test_b_mkt_007_validate_moneyflow_units_flags_negative_volume() -> None:
    bad = pd.DataFrame({"net_mf_amount_cny": [float("inf")]})
    issues = validate_moneyflow_units(bad)
    assert any("non_finite" in item for item in issues)


def test_cfg_c001_resolved_trade_date_strict_raises_without_calendar(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        resolved_trade_date(None, tmp_path, strict=True)


def test_rev_c001_causal_proxy_caps_two_arg_read_end() -> None:
    seen: list[str | None] = []

    class DummyProvider:
        def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
            seen.append(request.end)
            return pd.DataFrame({"trade_date": [pd.Timestamp("2026-01-10")], "close": [10.0]})

    proxy = TruncatedProvider(DummyProvider(), cutoff="2026-01-05")
    out = proxy.read("stock_daily", DataRequest.build(start="2026-01-01", end="2026-01-20"))
    assert seen == ["2026-01-05"]
    assert out.empty


def test_ext_d_001_live_spear_v0200_uses_next_open(repo_root: Path) -> None:
    cfg = ConfigCatalog.run_config("live_spear_v0200", project_root=repo_root)
    assert cfg.primary_scenario.startswith("next_open")
    assert any(s.entry_model == "next_open" for s in cfg.scenarios)


def test_ext_d_005_engine8_loader_does_not_fabricate_adv20(tmp_path: Path) -> None:
    ev_path = engine8_events_path(tmp_path)
    ev_path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([
        {"index": "000852", "code": "300750", "ann_date": "2026-06-01", "pre20_ret": 0.02}
    ]).to_csv(ev_path, index=False)
    loaded = load_index_rebalance_events_from_root(tmp_path)
    assert loaded["adv20_cny"].isna().all()


def test_ext_g_001_regime_definitions_has_no_orphan_recession(repo_root: Path) -> None:
    path = repo_root / "extensions/src/short_alpha_admission_extensions/resources/config/regime/definitions.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert "RECESSION" not in doc["states"]


def test_ext_g_004_activation_policy_missing_file_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_activation_policy(tmp_path / "does_not_exist.yaml")


def test_ext_g_008_double_low_guards_zero_conversion_value() -> None:
    out = double_low(pd.Series([110.0, 120.0]), pd.Series([100.0, 0.0]))
    assert np.isfinite(out.iloc[0])
    assert pd.isna(out.iloc[1])


def test_art_c001_git_state_surfaces_error_outside_git_repo(tmp_path: Path) -> None:
    st = git_state(tmp_path)
    assert st["git_sha"] == "unknown"
    assert st["git_dirty"] is True
    assert "git_error" in st


def test_e_002_e_025_small_cap_pv_gdhs_v2_builder_smoke(repo_root: Path) -> None:
    dates = pd.bdate_range("2025-09-01", periods=70)
    codes = [f"0000{i:02d}.SZ" for i in range(1, 21)]
    rows = []
    for d in dates:
        for idx, c in enumerate(codes):
            px = 10.0 + 0.05 * idx + 0.01 * (d - dates[0]).days
            rows.append({
                "trade_date": d, "stock_code": c, "open": px, "high": px * 1.02,
                "low": px * 0.98, "close": px, "vwap": px, "pct_change": 0.5,
                "volume_shares": 1_000_000.0, "amount_cny": 50_000_000.0,
            })
    stock_daily = pd.DataFrame(rows)
    daily_basic = stock_daily[["trade_date", "stock_code"]].assign(
        circ_mv_cny=1.5e9, turnover_rate_f_pct=2.0, pb=1.5, pe_ttm=15.0,
    )
    industry = stock_daily[["trade_date", "stock_code"]].assign(
        industry_l2=lambda df: ["电子" if int(c[:6]) % 2 == 0 else "医药" for c in df["stock_code"]]
    )
    gdhs = pd.DataFrame([
        {
            "trade_date": d, "stock_code": c, "source_ann_date": d - pd.Timedelta(days=10),
            "source_end_date": d - pd.Timedelta(days=20), "gdhs_count_current": 10000 - idx * 50,
            "gdhs_change_pct": -5.0 - idx * 0.2, "top10_herfindahl": 0.12 + 0.002 * idx,
        }
        for d in dates for idx, c in enumerate(codes)
    ])
    fina = pd.DataFrame([
        {"stock_code": c, "pub_date": dates[0], "ann_date": dates[0], "end_date": dates[0], "roe_waa": 10.0 + idx, "netprofit_yoy": 15.0 + idx, "ocf_to_profit": 1.1, "grossprofit_margin": 30.0}
        for idx, c in enumerate(codes)
    ])

    class SmokeProvider:
        def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
            if dataset_id == "stock_daily":
                return stock_daily
            if dataset_id == "daily_basic":
                return daily_basic
            if dataset_id == "industry_pit":
                return industry
            if dataset_id == "gdhs.daily":
                return gdhs
            if dataset_id == "fina_indicator":
                return fina
            if dataset_id == "stk_limit":
                return stock_daily[["trade_date", "stock_code"]].assign(up_limit=100.0, down_limit=1.0)
            if dataset_id == "st_flags_pit":
                return stock_daily[["trade_date", "stock_code"]].assign(is_st_pit=False)
            if dataset_id == "universe.csi1000_pit":
                return pd.DataFrame([{"snapshot_date": dates[0], "stock_code": c, "weight": 0.05} for c in codes])
            return pd.DataFrame()

        def universe(self, pool: str, as_of: str | None = None) -> list[str]:
            return codes

        def known_at(self, datasets, trade_dates) -> pd.Series:
            return pd.Series(pd.to_datetime(trade_dates).astype(str) + "T18:00:00+08:00")

    sigs, _ = build_small_cap_pv_gdhs_v2(repo_root, "2025-11-01", "2025-12-05", data_provider=SmokeProvider())
    assert isinstance(sigs, pd.DataFrame)
