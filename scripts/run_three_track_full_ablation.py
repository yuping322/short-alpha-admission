"""Local Full-Tushare Three-Track Ablation & Audit Runner.

Usage (inside your local short-alpha-admission repo with SAA_DATA_ROOT configured):
    python scripts/run_three_track_full_ablation.py \
        --start 2024-01-02 --end 2026-12-11 \
        --output-dir output/three_track_local_ablation

Runs complete full-universe ablations against LocalTushareProvider (1,000 CSI1000 +
~5,000 All-A + real PIT fina_indicator + real option_pcr + real gdhs.daily):
  - Track B2: sniper_panic_pcr_breadth_v1 (Real PCR vs Fallback, VolScale ON vs OFF)
  - Track B3: idiosyncratic_open_flush_7d_v1 on full All-A (Profitable+5%Cap vs Raw)
  - Track C1: micro_cap_core_v2 vs micro_cap_core_v3 6-way layered guard ablation
              (Raw, CalendarCash, AcuteBreaker, DiffusionScaler, Cal+Diff, Full)
  - Track C2: small_cap_pv_gdhs_v2 (full CSI1000 + real gdhs.daily + real industry_pit)
  - Track A1: industry_heat_v3 vs industry_heat_v3r1 (ma_stop_window=0 vs 5)
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from short_alpha_admission.execution.accounting import daily_pnl
from short_alpha_admission.execution.simulator import ExecutionConfig, apply_execution
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission_extensions.data_sources.local_tushare import LocalTushareProvider
from short_alpha_admission_extensions.strategies.independent_research import (
    build_research_candidate,
)
from short_alpha_admission_extensions.strategies.industry_heat_enhanced import (
    build_industry_heat_v3_plus,
)
from short_alpha_admission_extensions.strategies.industry_heat_regime import (
    build_industry_heat_regime,
)
from short_alpha_admission_extensions.strategies.micro_cap_core import (
    build_micro_cap_core_v2,
    build_micro_cap_core_v3,
)
from short_alpha_admission_extensions.strategies.small_cap_pv_gdhs_v2 import (
    build_small_cap_pv_gdhs_v2,
)
from short_alpha_admission_extensions.strategies.sniper_panic_pcr_breadth import (
    build_sniper_panic_pcr_breadth,
)


def calc_metrics(ret: pd.Series, exp: pd.Series | None = None) -> dict[str, Any]:
    r = ret.fillna(0.0).sort_index()
    nav = (1.0 + r).cumprod()
    years = len(r) / 252.0
    total = float(nav.iloc[-1] - 1.0) if len(nav) else 0.0
    cagr = float(nav.iloc[-1] ** (1.0 / years) - 1.0) if years > 0 else 0.0
    vol = float(r.std(ddof=1) * np.sqrt(252.0)) if len(r) > 1 else 0.0
    sharpe = float((r.mean() * 252.0) / vol) if vol > 1e-12 else 0.0
    mdd = float((nav / nav.cummax() - 1.0).min()) if len(nav) else 0.0
    calmar = float(cagr / abs(mdd)) if abs(mdd) > 1e-12 else 0.0
    ann = {
        yr: float((1.0 + r[r.index.year == yr]).prod() - 1.0) if (r.index.year == yr).any() else np.nan
        for yr in (2024, 2025, 2026)
    }
    avg_exp = float(exp.reindex(r.index).fillna(0.0).mean()) if exp is not None else 1.0
    return {
        "Total_Ret_%": round(total * 100, 2),
        "CAGR_%": round(cagr * 100, 2),
        "Ann_Vol_%": round(vol * 100, 2),
        "Sharpe": round(sharpe, 2),
        "Max_DD_%": round(mdd * 100, 2),
        "Calmar": round(calmar, 2),
        "Avg_Exposure_%": round(avg_exp * 100, 1),
        "Ret_2024_%": round(ann[2024] * 100, 2) if np.isfinite(ann[2024]) else np.nan,
        "Ret_2025_%": round(ann[2025] * 100, 2) if np.isfinite(ann[2025]) else np.nan,
        "Ret_2026_%": round(ann[2026] * 100, 2) if np.isfinite(ann[2026]) else np.nan,
    }


def eval_signals(
    signals: pd.DataFrame,
    exec_prices: pd.DataFrame,
    sessions: pd.DatetimeIndex,
    *,
    one_way_cost: float = 0.0015,
    capital_base_cny: float = 10_000_000.0,
    ma_stop_window: int = 0,
) -> tuple[pd.Series, pd.Series, int]:
    if signals is None or signals.empty:
        return pd.Series(0.0, index=sessions), pd.Series(0.0, index=sessions), 0
    cfg = ExecutionConfig(
        one_way_cost=one_way_cost,
        capital_base_cny=capital_base_cny,
        entry_model="next_vwap",
        apply_slippage=True,
        slippage_mode="adv",
        ma_stop_window=ma_stop_window,
    )
    execs = apply_execution(signals, exec_prices, cfg, calendar=sessions)
    pnl_df, _ = daily_pnl(
        execs, exec_prices, cost=one_way_cost, calendar=sessions, netted_rebalance=True,
    )
    if pnl_df.empty:
        return pd.Series(0.0, index=sessions), pd.Series(0.0, index=sessions), len(execs)
    pnl_df["trade_date"] = pd.to_datetime(pnl_df["trade_date"])
    pnl_df = pnl_df.set_index("trade_date").sort_index()
    r = pnl_df["net_return"].reindex(sessions).fillna(0.0)
    e = pnl_df["capital_usage"].reindex(sessions).fillna(0.0) if "capital_usage" in pnl_df.columns else pd.Series(0.0, index=sessions)
    return r, e, len(execs)


def main() -> None:
    ap = argparse.ArgumentParser(description="Run local full-Tushare Three-Track P0 ablation suite.")
    ap.add_argument("--data-root", type=str, default=None, help="Path to SAA_DATA_ROOT (defaults to env).")
    ap.add_argument("--start", type=str, default="2024-01-02")
    ap.add_argument("--end", type=str, default="2026-12-11")
    ap.add_argument("--capital-cny", type=float, default=10_000_000.0)
    ap.add_argument("--cost-bps", type=float, default=15.0)
    ap.add_argument("--output-dir", type=str, default="output/three_track_local_ablation")
    args = ap.parse_args()

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cost = float(args.cost_bps) / 10_000.0

    provider = LocalTushareProvider(Path(args.data_root)) if args.data_root else LocalTushareProvider()
    cal = provider.read("trade_calendar", DataRequest.build(start=args.start, end=args.end))
    sessions = pd.DatetimeIndex(sorted(pd.to_datetime(cal["trade_date"]).unique()))
    exec_prices = provider.read(
        "stock_daily",
        DataRequest.build(
            start=str((pd.Timestamp(args.start) - pd.Timedelta(days=30)).date()),
            end=str((pd.Timestamp(args.end) + pd.Timedelta(days=20)).date()),
        ),
    )
    limits = provider.read(
        "stk_limit",
        DataRequest.build(
            start=str((pd.Timestamp(args.start) - pd.Timedelta(days=30)).date()),
            end=str((pd.Timestamp(args.end) + pd.Timedelta(days=20)).date()),
        ),
    )
    if limits is not None and not limits.empty:
        exec_prices = exec_prices.merge(
            limits[["stock_code", "trade_date", "up_limit", "down_limit"]].drop_duplicates(["stock_code", "trade_date"]),
            on=["stock_code", "trade_date"],
            how="left",
        )

    rows: list[dict[str, Any]] = []
    ret_map: dict[str, pd.Series] = {}

    def run_case(label: str, fn, *, ma_stop: int = 0) -> None:
        print(f"Running {label} ...")
        try:
            sigs, _ = fn()
            r, e, n = eval_signals(
                sigs, exec_prices, sessions,
                one_way_cost=cost, capital_base_cny=args.capital_cny, ma_stop_window=ma_stop,
            )
            m = calc_metrics(r, e)
            rows.append({"Strategy": label, "Execs": n, **m})
            ret_map[label] = r
        except Exception as exc:
            print(f"  [SKIP/ERROR] {label}: {exc}")
            rows.append({"Strategy": label, "Execs": -1, "Error": str(exc)})

    root = Path(".")
    # Track B2
    run_case("B2_Panic_VolScale_ON", lambda: build_sniper_panic_pcr_breadth(root, args.start, args.end, use_hs300_vol_scale=True, data_provider=provider))
    run_case("B2_Panic_VolScale_OFF", lambda: build_sniper_panic_pcr_breadth(root, args.start, args.end, use_hs300_vol_scale=False, data_provider=provider))

    # Track B3 (full All-A)
    run_case("B3_OpenFlush7d_P0(Profit+5%Cap)", lambda: build_research_candidate(root, args.start, args.end, data_provider=provider, kind="open_flush", require_profitable=True, max_single_weight=0.05))
    run_case("B3_OpenFlush7d_Raw", lambda: build_research_candidate(root, args.start, args.end, data_provider=provider, kind="open_flush", require_profitable=False, max_single_weight=1.0))

    # Track C1 layered ablation (v2 vs v3)
    run_case("C1_MicroCap_v2_Baseline", lambda: build_micro_cap_core_v2(root, args.start, args.end, pool="csi1000", top_n=75, data_provider=provider))
    for name, cal_on, brk_on, dif_on in [
        ("C1_v3_Raw(GuardsOFF)", False, False, False),
        ("C1_v3_CalendarONLY", True, False, False),
        ("C1_v3_AcuteBreakerONLY", False, True, False),
        ("C1_v3_DiffusionONLY", False, False, True),
        ("C1_v3_Cal+Diffusion(NoBreaker)", True, False, True),
        ("C1_v3_FULL(All3Guards)", True, True, True),
    ]:
        run_case(
            name,
            lambda c=cal_on, b=brk_on, d=dif_on: build_micro_cap_core_v3(
                root, args.start, args.end, pool="csi1000", buy_n=40, hold_n=60,
                use_calendar_cash=c, use_acute_breaker=b, use_diffusion_scaler=d,
                data_provider=provider,
            ),
        )

    # Track C2 (real gdhs.daily)
    run_case("C2_SmallCap_PV_GDHS_v2", lambda: build_small_cap_pv_gdhs_v2(root, args.start, args.end, pool="csi1000", data_provider=provider))

    # Track A1 (v3 vs v3r1 with MA5 stop)
    run_case("A1_IndustryHeat_v3_Baseline", lambda: build_industry_heat_regime(root, args.start, args.end, pool="csi1000", data_provider=provider), ma_stop=0)
    run_case("A1_IndustryHeat_v3r1_NoStop", lambda: build_industry_heat_v3_plus(root, args.start, args.end, pool="csi1000", data_provider=provider), ma_stop=0)
    run_case("A1_IndustryHeat_v3r1_MA5Stop", lambda: build_industry_heat_v3_plus(root, args.start, args.end, pool="csi1000", data_provider=provider), ma_stop=5)

    lb = pd.DataFrame(rows)
    lb_path = out_dir / "local_full_ablation_leaderboard.csv"
    lb.to_csv(lb_path, index=False, encoding="utf-8-sig")
    print("\n================ LOCAL FULL-TUSHARE ABLATION LEADERBOARD ================")
    print(lb.to_string(index=False))

    if ret_map:
        corr = pd.DataFrame(ret_map).corr().round(3)
        corr_path = out_dir / "local_full_ablation_correlation.csv"
        corr.to_csv(corr_path, encoding="utf-8-sig")
        print(f"\nSaved leaderboard -> {lb_path}\nSaved correlation -> {corr_path}")


if __name__ == "__main__":
    main()
