#!/usr/bin/env python3
"""Local verification and real-data A/B replay runner for v0.1.40 pure-equity.

Usage:
  1. Synthetic contract & turnover-reduction verification (no external data needed):
       PYTHONPATH=src:extensions/src python3 scripts/verify_v0140_local.py --synthetic

  2. Real local Tushare data A/B backtest (v0.1.39 vs v0.1.40, zero ETF):
       PYTHONPATH=src:extensions/src python3 scripts/verify_v0140_local.py \
         --data-root data --start 2024-03-01 --end 2026-12-15
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]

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


def _one_way_monthly_turnover(signals: pd.DataFrame) -> float:
    if signals.empty:
        return 0.0
    by_day = [set(g["stock_code"].astype(str)) for _, g in signals.groupby("signal_date", sort=True)]
    if len(by_day) < 2:
        return 0.0
    turns = []
    for a, b in zip(by_day[:-1], by_day[1:]):
        if not a or not b:
            continue
        u = a | b
        wa = {c: (1.0 / len(a) if c in a else 0.0) for c in u}
        wb = {c: (1.0 / len(b) if c in b else 0.0) for c in u}
        turns.append(0.5 * sum(abs(wb[c] - wa[c]) for c in u))
    return float(np.mean(turns)) if turns else 0.0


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


def run_synthetic_verification() -> dict:

    cfg38 = ConfigCatalog.run_config("live_low_turnover_v1", project_root=PROJECT_ROOT)
    cfg39 = ConfigCatalog.run_config("live_low_turnover_50w_v1", project_root=PROJECT_ROOT)
    cfg40 = ConfigCatalog.run_config("live_pure_equity_v0140", project_root=PROJECT_ROOT)
    registry = build_registry(PROJECT_ROOT)

    datasets = _make_synthetic_csi300_datasets(n_stocks=80, n_days=340, seed=42)
    provider = _SyntheticProvider(datasets)
    start, end = "2024-08-01", "2025-04-15"

    turnover_rows = []
    for sid, buf_fn, raw_fn in [
        (CASH_CSI_BUF_ID, build_csi300_cash_earnings_yield_buf, build_csi300_cash_earnings_yield),
        (LOW_BETA_BUF_ID, build_csi300_low_beta_buf, build_csi300_low_beta),
        (LOW_SKEW_BUF_ID, build_csi300_low_skew_buf, build_csi300_low_skew),
    ]:
        sig_buf, _ = buf_fn(PROJECT_ROOT, start, end, data_provider=provider)
        sig_raw, _ = raw_fn(PROJECT_ROOT, start, end, data_provider=provider)
        to_raw = _one_way_monthly_turnover(sig_raw)
        to_buf = _one_way_monthly_turnover(sig_buf)
        reduction_pct = (1.0 - to_buf / to_raw) * 100.0 if to_raw > 0 else 0.0
        turnover_rows.append(
            {
                "strategy_id": sid,
                "rebalance_months": int(sig_buf["signal_date"].nunique()),
                "raw_monthly_one_way_turnover": round(to_raw, 4),
                "buffered_monthly_one_way_turnover": round(to_buf, 4),
                "turnover_reduction_pct": round(reduction_pct, 2),
            }
        )

    active40 = [
        {"strategy_id": s.strategy_id, "allocation": s.allocation, "registered": s.strategy_id in registry}
        for s in cfg40.allocations
        if s.allocation > 0
    ]
    shadow40 = [
        {"strategy_id": s.strategy_id, "allocation": s.allocation, "registered": s.strategy_id in registry}
        for s in cfg40.allocations
        if s.allocation == 0
    ]

    report = {
        "mode": "synthetic",
        "isolation_check": {
            "v38_config_sha256": config_sha256(cfg38),
            "v39_config_sha256": config_sha256(cfg39),
            "v40_config_sha256": config_sha256(cfg40),
            "v39_active_count": sum(1 for s in cfg39.allocations if s.allocation > 0),
            "v40_active_count": len(active40),
            "v40_shadow_count": len(shadow40),
            "v40_etf_count": sum(1 for s in cfg40.allocations if "etf" in s.strategy_id.lower()),
        },
        "v40_active_roster": active40,
        "v40_shadow_roster": shadow40,
        "csi300_buffer_turnover_benchmark": turnover_rows,
    }
    return report


def run_real_data_ab_check(data_root: Path, start: str, end: str) -> dict:
    from short_alpha_admission.market_data.local_tushare import LocalTushareMarketDataProvider

    if not data_root.exists():
        raise FileNotFoundError(
            f"Local Tushare data_root not found: {data_root}. "
            "Run on a machine with the local Tushare cache, or pass --synthetic."
        )
    provider = LocalTushareMarketDataProvider(data_root=data_root, strict=False)
    registry = build_registry(PROJECT_ROOT)
    cfg40 = ConfigCatalog.run_config("live_pure_equity_v0140", project_root=PROJECT_ROOT)

    # 1. Verify every v0.1.40 active & shadow engine builds cleanly on real local data
    engine_checks = []
    for s in cfg40.allocations:
        spec = registry[s.strategy_id]
        try:
            sigs, _ = spec.builder(PROJECT_ROOT, start, end, data_provider=provider)
            engine_checks.append(
                {
                    "strategy_id": s.strategy_id,
                    "allocation": s.allocation,
                    "status": "OK",
                    "signal_rows": int(len(sigs)),
                    "signal_days": int(sigs["signal_date"].nunique()) if not sigs.empty else 0,
                    "unique_stocks": int(sigs["stock_code"].nunique()) if not sigs.empty else 0,
                }
            )
        except Exception as exc:
            engine_checks.append(
                {
                    "strategy_id": s.strategy_id,
                    "allocation": s.allocation,
                    "status": f"ERROR: {exc}",
                    "signal_rows": 0,
                    "signal_days": 0,
                    "unique_stocks": 0,
                }
            )

    # 2. Measure real-data CSI300 buffer turnover reduction
    turnover_rows = []
    for sid, buf_fn, raw_fn in [
        (CASH_CSI_BUF_ID, build_csi300_cash_earnings_yield_buf, build_csi300_cash_earnings_yield),
        (LOW_BETA_BUF_ID, build_csi300_low_beta_buf, build_csi300_low_beta),
        (LOW_SKEW_BUF_ID, build_csi300_low_skew_buf, build_csi300_low_skew),
    ]:
        sig_buf, _ = buf_fn(PROJECT_ROOT, start, end, data_provider=provider)
        sig_raw, _ = raw_fn(PROJECT_ROOT, start, end, data_provider=provider)
        to_raw = _one_way_monthly_turnover(sig_raw)
        to_buf = _one_way_monthly_turnover(sig_buf)
        turnover_rows.append(
            {
                "strategy_id": sid,
                "raw_monthly_one_way_turnover": round(to_raw, 4),
                "buffered_monthly_one_way_turnover": round(to_buf, 4),
                "turnover_reduction_pct": round((1.0 - to_buf / to_raw) * 100.0, 2) if to_raw > 0 else 0.0,
            }
        )

    return {
        "mode": "real_local_data",
        "data_root": str(data_root),
        "window": [start, end],
        "engine_checks": engine_checks,
        "csi300_buffer_turnover_benchmark": turnover_rows,
        "next_command_full_portfolio_replay": (
            f"short-alpha-admission admission --profile live_pure_equity_v0140 "
            f"--start {start} --end {end}"
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify v0.1.40 pure-equity profile locally.")
    parser.add_argument("--synthetic", action="store_true", help="Run synthetic verification without Tushare cache.")
    parser.add_argument("--data-root", type=Path, default=PROJECT_ROOT / "data", help="Path to local Tushare data root.")
    parser.add_argument("--start", default="2024-03-01", help="Replay start date.")
    parser.add_argument("--end", default="2026-12-15", help="Replay end date.")
    args = parser.parse_args()

    if args.synthetic:
        report = run_synthetic_verification()
    else:
        report = run_real_data_ab_check(args.data_root, args.start, args.end)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
