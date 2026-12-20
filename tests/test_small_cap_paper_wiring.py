from __future__ import annotations

import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys

import pandas as pd

from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission.execution.small_cap_adapter import SmallCapConfig
from short_alpha_admission.paper import main
from short_alpha_admission.paper.evidence import session_artifact_issues
from short_alpha_admission.paper.rebalance import plan_small_cap_paper_orders
from short_alpha_admission.plugins.configs import run_config


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "scripts"))


def test_plan_small_cap_paper_orders_filters_price_adv_and_sweeps_cash() -> None:
    targets = pd.DataFrame([
        {"stock_code": "sh.600001", "industry": "Bank", "feasible_weight": 0.12},
        {"stock_code": "sh.600002", "industry": "Tech", "feasible_weight": 0.10},
        {"stock_code": "sh.600003", "industry": "HighPrice", "feasible_weight": 0.15},
        {"stock_code": "sh.600004", "industry": "Illiquid", "feasible_weight": 0.14},
    ])
    ref_prices = {
        "sh.600001": 10.0,
        "sh.600002": 20.0,
        "sh.600003": 120.0,  # filtered out by max_price_cny=50
        "sh.600004": 15.0,   # filtered out by min_adv_cny=30M
    }
    adv_map = {
        "sh.600001": 80_000_000.0,
        "sh.600002": 50_000_000.0,
        "sh.600003": 90_000_000.0,
        "sh.600004": 12_000_000.0,  # below 30M floor
    }
    cfg = SmallCapConfig(capital_cny=300_000.0, max_positions=30, max_industry_weight=1.0)
    plan = plan_small_cap_paper_orders(
        targets,
        current_holdings=None,
        small_cap_config=cfg,
        reference_prices=ref_prices,
        adv20_map=adv_map,
        signal_date="2026-12-07",
        planned_entry_date="2026-12-08",
    )

    adapted = plan["targets"]
    orders = plan["orders"]
    assert list(adapted["stock_code"]) == ["sh.600001", "sh.600002"]
    assert (adapted["price"] <= 50.0).all()
    assert (adapted["target_shares"] % 100 == 0).all()
    assert list(orders["side"]) == ["BUY", "BUY"]
    assert "signal_date" in orders.columns and "planned_entry_date" in orders.columns
    assert plan["summary"]["adv_filter_applied"] is True
    assert plan["summary"]["min_adv_cny"] == 30_000_000.0
    assert plan["summary"]["max_price_cny"] == 50.0


def test_plan_small_cap_paper_orders_adv20_from_multiday_dataframe() -> None:
    dates = pd.bdate_range("2026-11-01", periods=25)
    rows = []
    for dt in dates:
        rows.append({"stock_code": "sh.600010", "trade_date": dt, "close": 12.0, "amount_cny": 45_000_000.0})
        rows.append({"stock_code": "sh.600011", "trade_date": dt, "close": 12.0, "amount_cny": 15_000_000.0})
    bars = pd.DataFrame(rows)
    targets = pd.DataFrame([
        {"stock_code": "sh.600010", "feasible_weight": 0.05},
        {"stock_code": "sh.600011", "feasible_weight": 0.08},
    ])
    cfg = SmallCapConfig(capital_cny=500_000.0, max_positions=40, max_industry_weight=1.0)
    plan = plan_small_cap_paper_orders(
        targets,
        current_holdings={"sh.600010": 40000},  # small delta (<30% deadband) -> skipped
        small_cap_config=cfg,
        reference_prices=bars,
        adv20_map=bars,
    )
    assert list(plan["targets"]["stock_code"]) == ["sh.600010"]
    assert plan["summary"]["skipped_no_trade_band"] == 1
    assert plan["orders"].empty


def _make_synthetic_paper_env(tmp_path: Path, monkeypatch):
    config = run_config("live_pure_equity_v0142", project_root=PROJECT_ROOT)
    sid = "zz1800_div_lowto_capwt_30d_v1"
    spec = main.resolve_registry(PROJECT_ROOT, [sid])[0]

    stock_specs = [
        ("sh.600001", 10.0, 60_000_000.0, "Bank", 0.30),
        ("sh.600002", 25.0, 55_000_000.0, "Tech", 0.25),
        ("sh.600003", 120.0, 90_000_000.0, "Liquor", 0.25),   # >50 CNY price cap
        ("sh.600004", 18.0, 12_000_000.0, "Micro", 0.20),     # <30M ADV floor
    ]

    def build(_root, _start, end, *, data_provider):
        frame = pd.DataFrame([
            {"signal_date": end, "stock_code": code, "target_weight": w}
            for code, _px, _adv, _ind, w in stock_specs
        ])
        return normalise_signals(frame, sid, spec.version, spec.hold_days, "test", "test", "test"), pd.DataFrame()

    class Provider:
        def read(self, dataset, request):
            dates = pd.bdate_range(request.start, request.end)
            if dataset == "trade_calendar":
                return pd.DataFrame({"trade_date": dates, "is_open": 1})
            rows = []
            for dt in dates:
                for code, px, adv, ind, _w in stock_specs:
                    if request.stock_codes and code not in request.stock_codes:
                        continue
                    if dataset == "stock_daily":
                        rows.append({
                            "trade_date": dt, "stock_code": code,
                            "open": px, "close": px, "vwap": px,
                            "volume_shares": adv / px, "amount_cny": adv,
                        })
                    elif dataset == "stk_limit":
                        rows.append({"trade_date": dt, "stock_code": code, "up_limit": px * 1.2, "down_limit": px * 0.8})
                    elif dataset == "st_flags_pit":
                        rows.append({"trade_date": dt, "stock_code": code, "is_st_pit": False})
                    elif dataset == "industry_pit":
                        rows.append({"trade_date": dt, "stock_code": code, "industry_l2": ind})
            return pd.DataFrame(rows)

        def snapshot(self):
            return {}

    monkeypatch.setattr(main, "resolve_registry", lambda *_: [replace(spec, builder=build)])
    monkeypatch.setattr(main, "local_provider_from_config", lambda *_: Provider())
    monkeypatch.setattr(main, "_source_health", lambda *_: pd.DataFrame())
    return config, sid


def test_run_paper_daily_default_off_produces_no_small_cap_artifacts(tmp_path: Path, monkeypatch) -> None:
    config, sid = _make_synthetic_paper_env(tmp_path, monkeypatch)
    session = main.run_paper_daily(
        root=tmp_path,
        project_root=PROJECT_ROOT,
        strategy_ids=[sid],
        trade_date="2026-12-07",
        history_start="2026-11-01",
        output_root=tmp_path,
        run_id="default_off_book",
        config=config,
        capital_base_cny=1_000_000.0,
        account_execution=True,
    )
    assert not (session / "small_cap_targets.parquet").exists()
    assert not (session / "small_cap_orders.parquet").exists()
    assert not (session / "small_cap_plan.json").exists()
    manifest = json.loads((session / "manifest.json").read_text(encoding="utf-8"))
    assert "small_cap_order_plan" not in manifest
    assert session_artifact_issues(session, manifest, require_forward_context=False) == []


def test_run_paper_daily_with_small_cap_config_end_to_end(tmp_path: Path, monkeypatch) -> None:
    import run_daily_paper_ci as ci_runner

    config, sid = _make_synthetic_paper_env(tmp_path, monkeypatch)
    sc_cfg = SmallCapConfig(
        capital_cny=300_000.0,
        max_positions=30,
        max_price_cny=50.0,
        min_adv_cny=30_000_000.0,
        max_industry_weight=1.0,
        cash_sweep_symbol="511880.SH",
    )
    common = dict(
        root=tmp_path,
        project_root=PROJECT_ROOT,
        strategy_ids=[sid],
        history_start="2026-11-01",
        output_root=tmp_path,
        run_id="small_cap_book",
        config=config,
        capital_base_cny=1_000_000.0,
        account_execution=True,
        small_cap_config=sc_cfg,
    )

    day1 = main.run_paper_daily(trade_date="2026-12-07", **common)
    manifest1 = json.loads((day1 / "manifest.json").read_text(encoding="utf-8"))
    assert session_artifact_issues(day1, manifest1, require_forward_context=False) == []
    assert "small_cap_order_plan" in manifest1
    assert (day1 / "small_cap_targets.parquet").is_file()
    assert (day1 / "small_cap_orders.parquet").is_file()
    assert (day1 / "small_cap_plan.json").is_file()

    t1 = pd.read_parquet(day1 / "small_cap_targets.parquet")
    o1 = pd.read_parquet(day1 / "small_cap_orders.parquet")
    # High-price sh.600003 (>50) and illiquid sh.600004 (<30M ADV) must be filtered out
    assert set(t1["stock_code"]) == {"sh.600001", "sh.600002"}
    assert set(o1["side"]) == {"BUY"}

    # Day 2: same targets -> prior small_cap_targets carried over, zero new orders needed
    day2 = main.run_paper_daily(trade_date="2026-12-08", **common)
    manifest2 = json.loads((day2 / "manifest.json").read_text(encoding="utf-8"))
    assert session_artifact_issues(day2, manifest2, require_forward_context=False) == []
    o2 = pd.read_parquet(day2 / "small_cap_orders.parquet")
    assert o2.empty

    # Markdown report renders the small-cap section cleanly
    md = ci_runner.render_daily_report_markdown(
        trade_date="2026-12-07",
        profile_id="live_pure_equity_v0142",
        book_id="small_cap_book",
        book_kind="REHEARSAL",
        session_dir=day1,
        refresh_status="SKIPPED",
        data_root=None,
    )
    assert "小资金实盘适配计划" in md
    assert "¥300,000" in md
    assert "sh.600001" in md


def test_ci_cli_build_small_cap_config_from_args() -> None:
    import run_daily_paper_ci as ci_runner

    off = argparse.Namespace(
        small_cap_budget=0.0,
        small_cap_max_positions=0,
        small_cap_max_price=50.0,
        small_cap_min_adv=30_000_000.0,
        small_cap_min_commission=0.0,
        small_cap_cash_sweep="511880.SH",
    )
    assert ci_runner.build_small_cap_config_from_args(off) is None

    cfg_30w = ci_runner.build_small_cap_config_from_args(
        argparse.Namespace(**{**vars(off), "small_cap_budget": 300_000.0})
    )
    assert cfg_30w is not None
    assert cfg_30w.capital_cny == 300_000.0
    assert cfg_30w.max_positions == 30
    assert cfg_30w.min_adv_cny == 30_000_000.0
    assert cfg_30w.cash_sweep_symbol == "511880.SH"

    cfg_50w = ci_runner.build_small_cap_config_from_args(
        argparse.Namespace(**{**vars(off), "small_cap_budget": 500_000.0, "small_cap_min_commission": 5.0, "small_cap_cash_sweep": "none"})
    )
    assert cfg_50w is not None
    assert cfg_50w.max_positions == 40
    assert cfg_50w.min_commission_cny == 5.0
    assert cfg_50w.cash_sweep_symbol is None
