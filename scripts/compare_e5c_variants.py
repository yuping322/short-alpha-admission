#!/usr/bin/env python3
"""Compare all E5c factor variants — comprehensive 3d/5d/10d with industry fix.

Usage:
    .venv/bin/python scripts/compare_e5c_variants.py

Output:
    var/short_alpha_review/e5c_variant_comparison_v3.csv
"""
from __future__ import annotations

import sys
import time
import os
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from short_alpha_admission.strategies.e5c import (
    _compute_embedded_factors,
    _apply_variant_scoring,
    _industry_neutralise,
    VARIANTS,
)
from short_alpha_admission.market_data.local_tushare import LocalTushareProvider, normalize_stock_code
from short_alpha_admission.market_data.contracts import DataRequest

DATA_ROOT = Path(os.environ.get("SAA_DATA_ROOT", ROOT / "data")).expanduser()
START = "2021-01-04"
END = "2026-06-30"
TOP_PCT = 0.25
HOLD_DAYS = [3, 5, 10]


def load_and_compute():
    """Load stock_daily + daily_basic raw + industry_pit, compute factors."""
    provider = LocalTushareProvider(DATA_ROOT)
    lb_start = "2020-10-01"
    request = DataRequest.build(start=lb_start, end=END)

    # ── Stock daily ──
    daily = provider.read("stock_daily", request)
    if daily.empty:
        raise RuntimeError("stock_daily empty")
    n_stocks = daily.stock_code.nunique()
    n_dates = daily.trade_date.nunique()
    print(f"stock_daily: {len(daily):,} rows, {n_dates} dates, {n_stocks} stocks")

    # ── Daily basic (raw) — load ALL columns including ps ──
    data_root = DATA_ROOT / "data" if (DATA_ROOT / "data").exists() else DATA_ROOT
    raw_path = data_root / "tushare" / "daily_basic" / "all_daily_basic.parquet"
    if raw_path.exists():
        raw_basic = pd.read_parquet(raw_path)
        if "stock_code" not in raw_basic.columns:
            raw_basic["stock_code"] = raw_basic["ts_code"].map(normalize_stock_code)
        raw_basic = raw_basic[raw_basic["stock_code"].notna() & (raw_basic["stock_code"] != "")].copy()
        raw_basic["trade_date"] = pd.to_datetime(raw_basic["trade_date"])
        date_mask = (raw_basic["trade_date"] >= pd.Timestamp(lb_start)) & \
                    (raw_basic["trade_date"] <= pd.Timestamp(END))
        raw_basic = raw_basic[date_mask].copy()
        basic_cols = {"stock_code", "trade_date", "pb", "ps", "pe", "pe_ttm", "turnover_rate_f", "circ_mv"}
        available = [c for c in basic_cols if c in raw_basic.columns]
        basic_keep = raw_basic[available].copy()
        if "circ_mv" in basic_keep.columns:
            basic_keep["circ_mv_cny"] = pd.to_numeric(basic_keep["circ_mv"], errors="coerce") * 10_000.0
        if "turnover_rate_f" in basic_keep.columns:
            basic_keep["turnover_rate_f_pct"] = pd.to_numeric(basic_keep["turnover_rate_f"], errors="coerce")
        pre_len = len(daily)
        daily = daily.merge(basic_keep, on=["stock_code", "trade_date"], how="left", suffixes=("", "_db"))
        print(f"daily_basic loaded: {len(raw_basic):,} rows, {raw_basic.trade_date.nunique()} dates, "
              f"{raw_basic.stock_code.nunique()} stocks — merged → {len(daily):,} rows ({len(daily)-pre_len:+d})")
        for col in ["pb", "ps", "circ_mv_cny", "turnover_rate_f_pct"]:
            if col in daily.columns:
                print(f"  {col}: {daily[col].notna().sum():,} non-null")
    else:
        print("WARNING: daily_basic raw parquet not found")

    # ── Industry pit ──
    ind = provider.read("industry_pit", request)
    if not ind.empty:
        ind_dates = set(daily["trade_date"].unique())
        ind_sub = ind[ind["trade_date"].isin(ind_dates)].copy()
        if not ind_sub.empty:
            daily = daily.merge(ind_sub[["stock_code", "trade_date", "industry_l2"]],
                                on=["stock_code", "trade_date"], how="left")
            coverage = daily["industry_l2"].notna().mean()
            print(f"industry_pit merged: {ind_sub.trade_date.nunique()} dates, "
                  f"{ind_sub.stock_code.nunique()} stocks, "
                  f"{ind_sub.industry_l2.nunique()} industries — coverage: {coverage:.1%}")
    else:
        print("WARNING: industry_pit empty — industry variants will be inert")

    # ── Compute embedded factors ──
    panel = _compute_embedded_factors(daily)
    panel = panel[panel["trade_date"] >= START].copy()
    print(f"\nFactor panel: {len(panel):,} rows, {panel.trade_date.nunique()} dates, "
          f"{panel.stock_code.nunique()} stocks")

    # Print factor availability
    factor_cols = [c for c in panel.columns if c.startswith("factor_")]
    print(f"Factor columns: {len(factor_cols)}")
    aplus = ["pb_inv", "ps_inv", "pe_inv", "vwap_ratio", "turnover_reverse"]
    for f in aplus:
        if f in panel.columns:
            print(f"  {f}: {panel[f].notna().sum():,} non-null")
        else:
            print(f"  {f}: NOT AVAILABLE")

    return panel


def add_forward_column(panel: pd.DataFrame, horizon: int, col_name: str = "fwd_ret") -> None:
    panel.sort_values(["stock_code", "trade_date"], inplace=True)
    fwd = panel.groupby("stock_code")["close"].transform(lambda x: x.shift(-horizon) / x - 1)
    panel[col_name] = fwd


def daily_ls_ic(score: pd.Series, panel: pd.DataFrame, fwd_column: str,
                top_pct: float) -> pd.DataFrame:
    aligned = panel[["trade_date", "stock_code"]].copy()
    aligned["score"] = score.values
    aligned["fwd"] = panel[fwd_column].values
    rows = []
    for dt, grp in aligned.groupby("trade_date", sort=True):
        grp = grp.dropna(subset=["score", "fwd"])
        if len(grp) < 30:
            continue
        q = grp["score"].rank(method="first", pct=True)
        top = grp["fwd"][q >= 1 - top_pct].mean()
        bot = grp["fwd"][q <= top_pct].mean()
        ls_ret = top - bot
        rank_corr = grp["score"].rank().corr(grp["fwd"].rank())
        rows.append({"trade_date": dt, "ls_ret": ls_ret,
                      "ic": rank_corr if pd.notna(rank_corr) else 0.0,
                      "n": len(grp)})
    result = pd.DataFrame(rows)
    return result.set_index("trade_date") if not result.empty else pd.DataFrame()


def summary(perf: pd.DataFrame) -> dict:
    if perf.empty:
        return {"n_days": 0, "mean_ls": 0.0, "sharpe": 0.0, "win_rate": 0.0,
                "mean_ic": 0.0, "ic_sharpe": 0.0, "max_dd": 0.0, "total_ls": 0.0}
    ls = perf["ls_ret"].dropna().astype(float)
    ic = perf["ic"].dropna().astype(float)
    if ls.empty:
        return {"n_days": 0, "mean_ls": 0.0, "sharpe": 0.0, "win_rate": 0.0,
                "mean_ic": 0.0, "ic_sharpe": 0.0, "max_dd": 0.0, "total_ls": 0.0}
    cum = (1 + ls).cumprod()
    dd = (cum / cum.cummax() - 1).min()
    return {
        "n_days": len(ls),
        "mean_ls": float(ls.mean()),
        "sharpe": float(ls.mean() / ls.std() * (252**0.5)) if ls.std() > 0 else 0.0,
        "win_rate": float((ls > 0).mean()),
        "mean_ic": float(ic.mean()),
        "ic_sharpe": float(ic.mean() / ic.std() * (252**0.5)) if ic.std() > 0 else 0.0,
        "max_dd": float(dd),
        "total_ls": float(ls.sum()),
    }


def main():
    t0 = time.time()
    print("=" * 60)
    print("E5c Variant Comparison v3 — with industry fix")
    print("=" * 60)
    print("\nLoading data and computing factors...")
    panel = load_and_compute()
    print(f"Data ready in {time.time()-t0:.1f}s")

    # Viable variants
    factor_cols = set(panel.columns)
    industry_available = "industry_l2" in panel.columns

    viable = []
    for vname in sorted(VARIANTS):
        cfg = VARIANTS[vname]
        needed = set(cfg.get("gate_factors", []) + cfg.get("alpha_factors", [])
                     + cfg.get("extra_factors", []))
        missing = needed - factor_cols
        if missing:
            aplus_expected = {"pb_inv", "ps_inv", "pe_inv", "vwap_ratio", "turnover_reverse"}
            non_aplus_missing = missing - aplus_expected
            if non_aplus_missing:
                print(f"  {vname}: skipping — missing: {sorted(missing)}")
            else:
                print(f"  {vname}: A+ factors unavailable: {sorted(missing & aplus_expected)}")
        else:
            viable.append(vname)

    print(f"\nComparing {len(viable)} viable variants (total {len(VARIANTS)})")
    if not industry_available:
        print("WARNING: industry data not loaded — industry variants will be identical to base")

    industry_variants = [v for v in viable if "industry" in v]
    if industry_variants:
        print(f"Industry variants: {industry_variants}")

    all_rows = []
    fwd_cols = {}
    for hold in HOLD_DAYS:
        col = f"fwd_{hold}d"
        add_forward_column(panel, hold, col)
        fwd_cols[hold] = col

    for hold in HOLD_DAYS:
        fwd_col = fwd_cols[hold]
        print(f"\n{'='*60}")
        print(f"Hold days: {hold}")
        header = f"{'Variant':<28} {'Sharpe':>7} {'IC':>8} {'IC_Sharpe':>9} {'WR':>5} {'nDays':>6} {'MeanLS':>8}"
        print(header)
        print("-" * (28+7+8+9+5+6+8))
        for vname in viable:
            # For industry variants, apply industry neutralisation before scoring
            if vname in ("industry_neutral", "industry_gate_only") and industry_available:
                panel_copy = panel.copy()
                if vname == "industry_neutral":
                    panel_copy = _industry_neutralise(panel_copy)
                elif vname == "industry_gate_only":
                    cfg = VARIANTS.get(vname, {})
                    gate_cols = cfg.get("gate_factors", [])
                    if gate_cols:
                        panel_copy = _industry_neutralise(panel_copy, columns=gate_cols)
                score = _apply_variant_scoring(panel_copy, vname)
            else:
                score = _apply_variant_scoring(panel, vname)

            perf = daily_ls_ic(score, panel, fwd_col, TOP_PCT)
            s = summary(perf)
            all_rows.append({"variant": vname, "hold_days": hold, **s})
            if s["n_days"] > 0:
                print(f"{vname:<28} {s['sharpe']:>7.2f} {s['mean_ic']:>8.4f} "
                      f"{s['ic_sharpe']:>9.2f} {s['win_rate']:>5.2f} {s['n_days']:>6} {s['mean_ls']:>8.4f}")

    result = pd.DataFrame(all_rows)
    out_path = ROOT / "var" / "short_alpha_review" / "e5c_variant_comparison_v3.csv"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    result.to_csv(out_path, index=False)

    print(f"\n{'='*60}")
    print("Best variant per hold period (by Sharpe):")
    for hold in HOLD_DAYS:
        sub = result[result["hold_days"] == hold].sort_values("sharpe", ascending=False)
        if not sub.empty:
            best = sub.iloc[0]
            print(f"  Hold {hold}d: {best['variant']:<24} "
                  f"Sharpe {best['sharpe']:.2f} IC {best['mean_ic']:.4f} "
                  f"nDays {best['n_days']}")

    print(f"\n{'='*60}")
    print("Worst variant per hold period (by Sharpe):")
    for hold in HOLD_DAYS:
        sub = result[result["hold_days"] == hold].sort_values("sharpe", ascending=True)
        if not sub.empty:
            worst = sub.iloc[0]
            print(f"  Hold {hold}d: {worst['variant']:<24} "
                  f"Sharpe {worst['sharpe']:.2f} IC {worst['mean_ic']:.4f}")

    print(f"\n{'='*60}")
    result["sharpe_rank"] = result.groupby("hold_days")["sharpe"].rank(ascending=False)
    overall = result.groupby("variant").agg(
        avg_sharpe_rank=("sharpe_rank", "mean"),
        avg_sharpe=("sharpe", "mean"),
        avg_ic=("mean_ic", "mean"),
    ).sort_values("avg_sharpe_rank")
    print("Overall ranking (lower avg rank = better across all hold periods):")
    print(f"{'Variant':<28} {'AvgRank':>8} {'AvgSharpe':>10} {'AvgIC':>8}")
    print("-" * (28+8+10+8))
    for variant, row in overall.iterrows():
        print(f"{variant:<28} {row['avg_sharpe_rank']:>8.2f} {row['avg_sharpe']:>10.2f} {row['avg_ic']:>8.4f}")

    top3 = overall.head(3)
    print(f"\nTop 3 recommended variants:")
    for variant, row in top3.iterrows():
        print(f"  {variant:<28} avg_sharpe={row['avg_sharpe']:.2f} avg_ic={row['avg_ic']:.4f}")

    print(f"\nSaved to {out_path}")
    print(f"Total time: {time.time()-t0:.1f}s")

    print(f"\n{'='*60}")
    print("5d hold period — detailed (top 5 by Sharpe):")
    sub5 = result[result["hold_days"] == 5].sort_values("sharpe", ascending=False).head(5)
    for _, row in sub5.iterrows():
        print(f"  {row['variant']:<24} Sharpe={row['sharpe']:.2f} IC={row['mean_ic']:.4f} "
              f"WR={row['win_rate']:.2f} DD={row['max_dd']:.2%}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
