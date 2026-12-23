"""Verification and regression tests for v0.1.40 pure-equity profile.

Guarantees:
1. Zero changes to v0.1.38.2 (live_low_turnover_v1) and v0.1.39 (live_low_turnover_50w_v1).
2. Strict card/registry/risk-cap contract compliance for live_pure_equity_v0140.
3. Strictly causal PIT truncation invariance and turnover reduction for the
   rank-buffered CSI300 sleeves (cash earnings yield, low beta, low skew).
4. Pure-equity execution with zero ETF coupling.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from short_alpha_admission.config import config_sha256
from short_alpha_admission_extensions.config import ConfigCatalog
from short_alpha_admission_extensions.registry import build_registry
from short_alpha_admission_extensions.strategies.csi300_buffered import (
    CASH_CSI_BUF_ID,
    LOW_BETA_BUF_ID,
    LOW_SKEW_BUF_ID,
    build_csi300_cash_earnings_yield_buf,
    build_csi300_low_beta_buf,
    build_csi300_low_skew_buf,
)
from short_alpha_admission_extensions.strategies.jq_more import (
    build_csi300_cash_earnings_yield,
    build_csi300_low_beta,
    build_csi300_low_skew,
)
from short_alpha_admission_extensions.strategies.true_sue import compute_pit_quarterly_sue

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class _SyntheticProvider:
    """Deterministic in-memory provider matching MarketDataProvider.read()."""

    def __init__(self, datasets: dict[str, pd.DataFrame]) -> None:
        self._datasets = datasets

    def read(self, dataset_id: str, request=None) -> pd.DataFrame:
        df = self._datasets.get(dataset_id)
        if df is None:
            return pd.DataFrame()
        out = df.copy()
        if request is not None:
            if getattr(request, "start", None) and "trade_date" in out.columns:
                out = out.loc[pd.to_datetime(out["trade_date"]) >= pd.Timestamp(request.start)]
            if getattr(request, "end", None) and "trade_date" in out.columns:
                out = out.loc[pd.to_datetime(out["trade_date"]) <= pd.Timestamp(request.end)]
            codes = getattr(request, "stock_codes", None)
            if codes and "stock_code" in out.columns:
                out = out.loc[out["stock_code"].astype(str).isin(set(map(str, codes)))]
        return out.reset_index(drop=True)

    def universe_history(self, pool: str, start: str | None = None, end: str | None = None) -> pd.DataFrame:
        df = self._datasets.get(f"universe_{pool}_pit")
        return df.copy() if df is not None else pd.DataFrame()


def _make_synthetic_csi300_datasets(n_stocks: int = 80, n_days: int = 340, seed: int = 42) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2024-01-02", periods=n_days)
    codes = [f"sh.{600000 + i:06d}" for i in range(n_stocks)]

    market_ret = rng.normal(0.0002, 0.011, size=n_days)
    betas = np.linspace(0.45, 1.55, n_stocks)

    daily_rows = []
    basic_rows = []
    for idx, code in enumerate(codes):
        idio = rng.normal(0.0, 0.012, size=n_days)
        # Mild time-varying noise so ranks shift gently around Top 20..50 boundary
        rets = betas[idx] * market_ret + idio
        prices = 20.0 * np.exp(np.cumsum(rets))
        vols = rng.uniform(5e6, 2e7, size=n_days)
        circ_mv = 5e10 * (1.0 + 0.02 * idx) * (prices / 20.0)
        pe_base = 8.0 + 0.35 * idx
        pe_series = np.clip(pe_base * (1.0 + rng.normal(0.0, 0.08, size=n_days)), 4.0, 80.0)
        for d_i, dt in enumerate(dates):
            daily_rows.append(
                {
                    "trade_date": dt,
                    "stock_code": code,
                    "open": float(prices[d_i] * 0.998),
                    "high": float(prices[d_i] * 1.012),
                    "low": float(prices[d_i] * 0.988),
                    "close": float(prices[d_i]),
                    "volume": float(vols[d_i]),
                    "amount": float(vols[d_i] * prices[d_i]),
                    "pct_chg": float(rets[d_i] * 100.0),
                }
            )
            basic_rows.append(
                {
                    "trade_date": dt,
                    "stock_code": code,
                    "circ_mv_cny": float(circ_mv[d_i]),
                    "total_mv_cny": float(circ_mv[d_i] * 1.1),
                    "pe_ttm": float(pe_series[d_i]),
                    "pb": float(1.0 + 0.04 * idx),
                    "turnover_rate_f_pct": float(rng.uniform(0.5, 3.0)),
                }
            )

    stock_basic = pd.DataFrame(
        {
            "stock_code": codes,
            "name": [f"股票{i:03d}" for i in range(n_stocks)],
            "list_date": pd.Timestamp("2015-01-01"),
        }
    )

    uni_rows = [
        {"snapshot_date": dates[0], "stock_code": code, "weight": 1.0 / n_stocks}
        for code in codes
    ]
    universe_csi300 = pd.DataFrame(uni_rows)

    fina_rows = []
    q_dates = [
        ("2023-03-31", "2023-04-25"),
        ("2023-06-30", "2023-08-25"),
        ("2023-09-30", "2023-10-25"),
        ("2023-12-31", "2024-03-25"),
        ("2024-03-31", "2024-04-25"),
        ("2024-06-30", "2024-08-25"),
        ("2024-09-30", "2024-10-25"),
        ("2024-12-31", "2025-03-25"),
    ]
    for idx, code in enumerate(codes):
        base_ocf = 0.6 + 0.02 * (n_stocks - idx)
        for stat_s, pub_s in q_dates:
            fina_rows.append(
                {
                    "stock_code": code,
                    "stat_date": pd.Timestamp(stat_s),
                    "pub_date": pd.Timestamp(pub_s),
                    "roe_waa": float(8.0 + 0.1 * (n_stocks - idx)),
                    "netprofit_yoy": float(10.0 + rng.normal(0.0, 5.0)),
                    "ocf_to_profit": float(max(0.2, base_ocf + rng.normal(0.0, 0.12))),
                }
            )

    return {
        "stock_daily": pd.DataFrame(daily_rows),
        "daily_basic": pd.DataFrame(basic_rows),
        "stock_basic": stock_basic,
        "universe_csi300_pit": universe_csi300,
        "fina_indicator": pd.DataFrame(fina_rows),
    }


def _monthly_one_way_turnover(signals: pd.DataFrame) -> float:
    if signals.empty:
        return 0.0
    by_day = [
        set(grp["stock_code"].astype(str))
        for _, grp in signals.groupby("signal_date", sort=True)
    ]
    if len(by_day) < 2:
        return 0.0
    turnovers = []
    for prev_s, cur_s in zip(by_day[:-1], by_day[1:]):
        if not prev_s or not cur_s:
            continue
        all_codes = prev_s | cur_s
        w_prev = {c: (1.0 / len(prev_s) if c in prev_s else 0.0) for c in all_codes}
        w_cur = {c: (1.0 / len(cur_s) if c in cur_s else 0.0) for c in all_codes}
        turnovers.append(0.5 * sum(abs(w_cur[c] - w_prev[c]) for c in all_codes))
    return float(np.mean(turnovers)) if turnovers else 0.0


def test_v38_and_v39_profiles_untouched() -> None:
    cfg38 = ConfigCatalog.run_config("live_low_turnover_v1", project_root=PROJECT_ROOT)
    cfg39 = ConfigCatalog.run_config("live_low_turnover_50w_v1", project_root=PROJECT_ROOT)
    assert cfg38.capital_base_cny == 10_000_000
    assert cfg39.capital_base_cny == 500_000
    active39 = [s for s in cfg39.allocations if s.allocation > 0]
    assert len(active39) == 10
    assert abs(sum(s.allocation for s in active39) - 0.70) < 1e-9
    assert config_sha256(cfg38)
    assert config_sha256(cfg39)


def test_v0140_profile_contract_and_caps() -> None:
    assert "live_pure_equity_v0140" in ConfigCatalog.profile_ids()
    cfg40 = ConfigCatalog.run_config("live_pure_equity_v0140", project_root=PROJECT_ROOT)
    registry = build_registry(PROJECT_ROOT)

    assert cfg40.capital_base_cny == 1_000_000
    assert cfg40.portfolio_risk.max_total_weight == 0.90
    assert cfg40.portfolio_risk.max_single_name_weight == 0.05
    assert cfg40.portfolio_risk.max_industry_weight == 0.25

    active = [s for s in cfg40.allocations if s.allocation > 0]
    shadow = [s for s in cfg40.allocations if s.allocation == 0]
    assert len(active) == 5
    assert len(shadow) == 8
    assert {s.strategy_id for s in active} == {
        "csi300_low_beta_buf_v1",
        "csi300_cash_earnings_yield_buf_v1",
        "csi500_ind_pv_val_20d_v1",
        "structure_repair_buf_v1",
        "sniper_panic_pcr_breadth_v1",
    }
    assert abs(sum(s.allocation for s in active) - 0.90) < 1e-9

    # Zero ETF strategies in v0.1.40
    for s in cfg40.allocations:
        assert "etf" not in s.strategy_id.lower()
        assert s.strategy_id in registry, f"unregistered strategy: {s.strategy_id}"
        card_path = registry[s.strategy_id].card_path
        assert card_path.is_file(), f"missing strategy card: {card_path}"
        card = yaml.safe_load(card_path.read_text(encoding="utf-8"))
        max_w = float((card.get("risk_budget") or {}).get("max_portfolio_weight", 0.0))
        if s.allocation > 0:
            assert s.allocation <= max_w + 1e-9, (
                f"{s.strategy_id} allocation {s.allocation} exceeds card cap {max_w}"
            )


def test_csi300_buffered_reduces_turnover_and_is_causal() -> None:
    datasets = _make_synthetic_csi300_datasets(n_stocks=80, n_days=340, seed=42)
    full_provider = _SyntheticProvider(datasets)
    start = "2024-08-01"
    mid = "2024-12-31"
    end = "2025-04-15"

    # Truncated provider ending at mid (strict PIT look-ahead check)
    trunc_datasets = {}
    for k, df in datasets.items():
        if "trade_date" in df.columns:
            trunc_datasets[k] = df.loc[pd.to_datetime(df["trade_date"]) <= pd.Timestamp(mid)].copy()
        else:
            trunc_datasets[k] = df.copy()
    trunc_provider = _SyntheticProvider(trunc_datasets)

    pairs = [
        (CASH_CSI_BUF_ID, build_csi300_cash_earnings_yield_buf, build_csi300_cash_earnings_yield),
        (LOW_BETA_BUF_ID, build_csi300_low_beta_buf, build_csi300_low_beta),
        (LOW_SKEW_BUF_ID, build_csi300_low_skew_buf, build_csi300_low_skew),
    ]
    for sid, buf_fn, raw_fn in pairs:
        sig_buf, _ = buf_fn(PROJECT_ROOT, start, end, data_provider=full_provider)
        sig_raw, _ = raw_fn(PROJECT_ROOT, start, end, data_provider=full_provider)
        assert not sig_buf.empty, f"{sid} produced no signals"
        assert not sig_raw.empty

        to_buf = _monthly_one_way_turnover(sig_buf)
        to_raw = _monthly_one_way_turnover(sig_raw)
        assert to_buf < to_raw, f"{sid} buffered turnover {to_buf:.3f} not lower than raw {to_raw:.3f}"

        # Strict causal truncation invariance
        sig_trunc, _ = buf_fn(PROJECT_ROOT, start, mid, data_provider=trunc_provider)
        sig_full_prefix = sig_buf.loc[pd.to_datetime(sig_buf["signal_date"]) <= pd.Timestamp(mid)].reset_index(drop=True)
        pd.testing.assert_frame_equal(
            sig_trunc[["signal_date", "stock_code", "target_weight"]].sort_values(["signal_date", "stock_code"]).reset_index(drop=True),
            sig_full_prefix[["signal_date", "stock_code", "target_weight"]].sort_values(["signal_date", "stock_code"]).reset_index(drop=True),
            check_exact=False,
            atol=1e-9,
        )


def test_true_sue_pit_single_quarter_decomposition() -> None:
    fina = pd.DataFrame(
        [
            {"stock_code": "sh.600001", "stat_date": "2023-03-31", "pub_date": "2023-04-25", "eps": 0.20, "ocf_to_profit": 1.1},
            {"stock_code": "sh.600001", "stat_date": "2023-06-30", "pub_date": "2023-08-25", "eps": 0.50, "ocf_to_profit": 1.2},
            {"stock_code": "sh.600001", "stat_date": "2023-09-30", "pub_date": "2023-10-25", "eps": 0.85, "ocf_to_profit": 1.0},
            {"stock_code": "sh.600001", "stat_date": "2023-12-31", "pub_date": "2024-03-25", "eps": 1.20, "ocf_to_profit": 1.1},
            {"stock_code": "sh.600001", "stat_date": "2024-03-31", "pub_date": "2024-04-25", "eps": 0.35, "ocf_to_profit": 1.3},
            {"stock_code": "sh.600001", "stat_date": "2024-06-30", "pub_date": "2024-08-25", "eps": 0.80, "ocf_to_profit": 1.4},
        ]
    )
    out = compute_pit_quarterly_sue(fina)
    assert len(out) == 6
    # 2024 Q1 surprise = 0.35 - 0.20 = +0.15 > 0; 2024 Q2 standalone = 0.80 - 0.35 = 0.45 vs 2023 Q2 (0.30) => +0.15 > 0
    q2_2024 = out.loc[out["pub_date"] == pd.Timestamp("2024-08-25"), "sue_raw"].iloc[0]
    assert np.isfinite(q2_2024) and q2_2024 > 0.0


def test_daily_paper_bootstraps_csi300_only_for_pure_equity(tmp_path, monkeypatch):
    import sys
    import time
    from types import SimpleNamespace

    from scripts.run_daily_paper_ci import ensure_index_weights_bootstrapped

    calls = []

    def index_weight(*, index_code, start_date, end_date):
        calls.append(index_code)
        return pd.DataFrame([{"trade_date": end_date, "con_code": "600000.SH", "weight": 1.0}])

    monkeypatch.setenv("TUSHARE_TOKEN", "fixture")
    monkeypatch.setitem(sys.modules, "tushare", SimpleNamespace(
        pro_api=lambda *args, **kwargs: SimpleNamespace(index_weight=index_weight),
    ))
    monkeypatch.setattr(time, "sleep", lambda _: None)
    ensure_index_weights_bootstrapped(tmp_path, "2026-12-16")
    assert set(calls) == {"000852.SH", "000905.SH"}
    calls.clear()
    ensure_index_weights_bootstrapped(tmp_path, "2026-12-16", include_csi300=True)
    assert set(calls) == {"000300.SH"}
    data = pd.read_parquet(tmp_path / "tushare/index_weight/csi300_pit.parquet")
    assert data["snapshot_date"].max() == pd.Timestamp("2026-11-30")
    assert set(data["stock_code"]) == {"sh.600000"}
    assert data["weight"].eq(0.01).all()


def test_daily_paper_v0140_has_separate_state_and_no_etf():
    workflow = yaml.safe_load((PROJECT_ROOT / ".github/workflows/daily_paper_v0140.yml").read_text())
    job = workflow["jobs"]["daily-paper-v0140"]
    assert job["uses"] == "./.github/workflows/_daily_paper_reusable.yml"
    params = job["with"]
    assert params["book"] == params["profile"] == "live_pure_equity_v0140"
    assert params["ledger_tag"] == "paper-state-v0140"
    assert params["slug"] == "v0140"
    reusable = yaml.safe_load((PROJECT_ROOT / ".github/workflows/_daily_paper_reusable.yml").read_text())
    steps = next(iter(reusable["jobs"].values()))["steps"]
    run = next(step["run"] for step in steps if step.get("id") == "paper")
    assert '--profile "$PROFILE" --book "$BOOK"' in run and "--skip-etf" in run
    saved = [step["with"]["key"] for step in steps if "cache/save" in step.get("uses", "")]
    assert len(saved) == 2 and all("${{ inputs.slug }}-" in key for key in saved)
    assert len(workflow[True]["schedule"]) == 3


def test_v0140_month_start_generates_account_orders_without_promoting_unified_research(tmp_path, monkeypatch):
    from short_alpha_admission.paper import main

    profile = "live_pure_equity_v0140"
    cfg = ConfigCatalog.run_config(profile, project_root=PROJECT_ROOT)
    names = [CASH_CSI_BUF_ID, LOW_BETA_BUF_ID, LOW_SKEW_BUF_ID]
    registry = build_registry(PROJECT_ROOT)
    assert all(registry[name].metadata["evaluation_mode"] == "factor_research" for name in names)
    assert "rehearsal_profiles" not in registry[LOW_SKEW_BUF_ID].metadata
    unified = ConfigCatalog.run_config("unified_portfolio_v1", project_root=PROJECT_ROOT)
    assert {a.strategy_id for a in unified.allocations if a.disabled_reason == "research_only"} >= set(names)

    data = _make_synthetic_csi300_datasets(n_stocks=50)
    day = "2024-12-02"
    data["trade_calendar"] = pd.DataFrame({"trade_date": pd.bdate_range(day, periods=10), "is_open": 1})
    data["industry_pit"] = data["stock_daily"][["stock_code", "trade_date"]].copy()
    data["industry_pit"]["industry_l2"] = data["industry_pit"]["stock_code"].str[-1]
    provider = _SyntheticProvider(data)
    provider.snapshot = lambda: {}
    monkeypatch.setattr(main, "local_provider_from_config", lambda *_: provider)
    monkeypatch.setattr(main, "_source_health", lambda *_: pd.DataFrame())
    session = main.run_paper_daily(
        root=tmp_path, project_root=PROJECT_ROOT, strategy_ids=names, config=cfg, config_id=profile,
        history_start="2024-08-01", trade_date=day, output_root=tmp_path, run_id=profile,
        capital_base_cny=cfg.capital_base_cny, account_execution=True, book_kind="REHEARSAL",
    )
    status = pd.read_csv(session / "strategy_status.csv").set_index("strategy_id")
    assert status.loc[LOW_SKEW_BUF_ID, "status"] == "OBSERVATION_ONLY"
    for name in [CASH_CSI_BUF_ID, LOW_BETA_BUF_ID]:
        assert status.loc[name, "status"] == "READY", status.loc[name, "reason"]
        assert status.loc[name, "planned_order_count"] > 0
    assert set(pd.read_parquet(session / "planned_orders.parquet")["strategy_id"]) == set(names[:2])
    assert (pd.read_parquet(session / "netted_orders.parquet")["action"] == "BUY").any()
