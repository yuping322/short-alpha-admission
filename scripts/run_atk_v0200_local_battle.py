#!/usr/bin/env python3
"""Local one-command offensive battle: live_attack_v0100 vs live_attack_v0200_cand vs cluster_v9 swap + Shared Event Cash Pool.

Designed for purely local execution on Tushare `data/` cache (no GitHub Actions required).

Usage:
    # 1. Instant synthetic contract & math smoke test:
    PYTHONPATH=src:extensions/src python3 scripts/run_atk_v0200_local_battle.py --smoke

    # 2. Run local admission replay for v0100 & v0200_cand on local Tushare cache:
    PYTHONPATH=src:extensions/src python3 scripts/run_atk_v0200_local_battle.py \
        --run-local --start 2024-03-01 --end 2026-12-18

    # 3. Compare existing RunBundles + Shared Event Cash Pool + 1,000x Block Bootstrap:
    PYTHONPATH=src:extensions/src:<path-to-fpe>/src python3 scripts/run_atk_v0200_local_battle.py \
        --bundle-v0100 var/short_alpha_review/runs/live_attack_v0100 \
        --bundle-v0200 var/short_alpha_review/runs/live_attack_v0200_cand
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]

V0100_WEIGHTS: dict[str, float] = {
    "csi500_micro_brar_gate_30d_v1": 0.25,
    "small_val_lowvol_rev_20d_v1": 0.25,
    "structure_repair_buf_v1": 0.15,
    "csi500_ind_pv_val_20d_v1": 0.15,
    "sniper_panic_pcr_breadth_v1": 0.10,
}

V0200_WEIGHTS: dict[str, float] = {
    "csi500_micro_brar_gate_30d_v1": 0.20,
    "small_val_lowvol_rev_20d_v1": 0.20,
    "right_trend_quality_mom_20d_v1": 0.20,
    "true_sue_v1": 0.15,
    "sniper_panic_pcr_breadth_v1": 0.10,
    "structure_repair_buf_v1": 0.05,
}

# Candidate 1-for-1 cluster_v9 swap
V0200_CLUSTER_V9_SWAP_WEIGHTS: dict[str, float] = {
    "alpha_governor_cluster_v9": 0.20,
    "csi500_micro_brar_gate_30d_v1": 0.20,
    "right_trend_quality_mom_20d_v1": 0.20,
    "small_val_lowvol_rev_20d_v1": 0.15,
    "true_sue_v1": 0.15,
}

# Real-Full-A-verified production offensive line (live_attack_v0201, 100% card-cap compliant)
V0201_WEIGHTS: dict[str, float] = {
    "csi500_micro_brar_gate_30d_v1": 0.25,
    "right_trend_quality_mom_20d_v1": 0.20,
    "alpha_governor_cluster_v9": 0.20,
    "csi500_ind_pv_val_20d_v1": 0.15,
    "sniper_panic_pcr_breadth_v1": 0.10,
}

# High-Attack Spear static 100%-invested weights (live_spear_v0100)
SPEAR_V0100_WEIGHTS: dict[str, float] = {
    "right_trend_quality_mom_20d_v1": 0.60,
    "linear_trend_momentum_v1": 0.30,
    "sniper_panic_pcr_breadth_v1": 0.10,
}


def compute_perf_metrics(ret: pd.Series) -> dict[str, float]:
    r = ret.fillna(0.0).astype(float)
    n = len(r)
    if n == 0:
        return {"total_ret": 0.0, "cagr": 0.0, "ann_vol": 0.0, "sharpe": 0.0, "mdd": 0.0, "calmar": 0.0}
    nav = (1.0 + r).cumprod()
    total = float(nav.iloc[-1] - 1.0)
    cagr = float((1.0 + total) ** (252.0 / n) - 1.0) if total > -1.0 else -1.0
    ann_vol = float(r.std(ddof=0) * np.sqrt(252.0))
    sharpe = float((r.mean() * 252.0) / ann_vol) if ann_vol > 1e-12 else 0.0
    down = np.minimum(r.to_numpy(dtype=float), 0.0)
    down_vol = float(np.sqrt(np.mean(down * down)) * np.sqrt(252.0))
    sortino = float((r.mean() * 252.0) / down_vol) if down_vol > 1e-12 else 0.0
    dd = nav / nav.cummax() - 1.0
    mdd = float(dd.min())
    calmar = float(cagr / abs(mdd)) if mdd < -1e-9 else 0.0
    return {
        "total_ret": round(total, 4),
        "cagr": round(cagr, 4),
        "ann_vol": round(ann_vol, 4),
        "sharpe": round(sharpe, 3),
        "sortino": round(sortino, 3),
        "mdd": round(mdd, 4),
        "calmar": round(calmar, 3),
    }


def compute_corr_and_neff(df: pd.DataFrame) -> dict[str, Any]:
    sub = df.fillna(0.0)
    cols = list(sub.columns)
    corr = sub.corr().fillna(0.0)
    n = len(cols)
    off = [float(corr.iloc[i, j]) for i in range(n) for j in range(i + 1, n)]
    eig = np.clip(np.linalg.eigvalsh(corr.to_numpy(dtype=float)), 0.0, None)
    s = float(eig.sum())
    neff = float((s * s) / float((eig * eig).sum())) if s > 0 else 0.0
    return {
        "n_engines": n,
        "mean_corr": round(float(np.mean(off)) if off else 0.0, 4),
        "max_corr": round(float(np.max(off)) if off else 0.0, 4),
        "effective_n": round(neff, 3),
    }


def simulate_shared_event_cash_pool(
    event_returns: pd.DataFrame,
    *,
    max_per_event: float = 0.60,
    idle_cash_ann_yield: float = 0.022,
) -> dict[str, Any]:
    """Simulate a shared mobility cash pool for low-occupancy event engines (sniper_panic / Engine8 / C2).

    Each trading day:
    - Active engines (nonzero return or signal) receive up to `max_per_event`, scaled down proportionally
      if sum > 1.0 so leverage never exceeds 1.0x.
    - Idle capital (1.0 - gross_deployed) earns `idle_cash_ann_yield / 252` (short-bond / MMF park).
    """
    sub = event_returns.fillna(0.0).astype(float)
    active_mask = sub.ne(0.0)
    raw_w = active_mask.astype(float) * float(max_per_event)
    gross = raw_w.sum(axis=1)
    scale = np.where(gross > 1.0, 1.0 / gross.replace(0.0, 1.0), 1.0)
    eff_w = raw_w.mul(scale, axis=0)
    eff_gross = eff_w.sum(axis=1)
    idle_w = (1.0 - eff_gross).clip(lower=0.0)
    daily_rf = float(idle_cash_ann_yield) / 252.0
    pool_ret = (eff_w * sub).sum(axis=1) + idle_w * daily_rf

    # Compare vs static equal-weight (1/N each, idle cash earning 0%)
    static_ret = sub.mean(axis=1)
    return {
        "engines": list(sub.columns),
        "avg_active_utilization": round(float(eff_gross.mean()), 4),
        "active_day_ratio": round(float((eff_gross > 0).mean()), 4),
        "shared_pool_perf": compute_perf_metrics(pool_ret),
        "static_equal_perf": compute_perf_metrics(static_ret),
    }


def block_bootstrap_sharpe_prob(
    ret_a: pd.Series,
    ret_b: pd.Series,
    *,
    n_trials: int = 1000,
    block_len: int = 10,
    seed: int = 20261220,
) -> float:
    """Estimate P(Sharpe(ret_a) > Sharpe(ret_b)) via circular block bootstrap."""
    aligned = pd.concat([ret_a.rename("a"), ret_b.rename("b")], axis=1).dropna()
    n = len(aligned)
    if n < block_len:
        return 0.5
    a = aligned["a"].to_numpy(dtype=float)
    b = aligned["b"].to_numpy(dtype=float)
    rng = np.random.default_rng(seed)
    n_blocks = int(np.ceil(n / block_len))
    wins = 0
    for _ in range(n_trials):
        starts = rng.integers(0, n, size=n_blocks)
        idx = np.concatenate([(s + np.arange(block_len)) % n for s in starts])[:n]
        sa_v = a[idx].std(ddof=0)
        sb_v = b[idx].std(ddof=0)
        sr_a = (a[idx].mean() / sa_v) if sa_v > 1e-12 else 0.0
        sr_b = (b[idx].mean() / sb_v) if sb_v > 1e-12 else 0.0
        if sr_a > sr_b:
            wins += 1
    return round(wins / float(n_trials), 4)


def evaluate_battle(ret_df: pd.DataFrame) -> dict[str, Any]:
    def _port(weights: dict[str, float]) -> pd.Series:
        cols = [c for c in weights if c in ret_df.columns]
        if not cols:
            return pd.Series(0.0, index=ret_df.index)
        w = pd.Series({c: weights[c] for c in cols})
        return ret_df[cols].fillna(0.0).mul(w, axis=1).sum(axis=1)

    r_v0100 = _port(V0100_WEIGHTS)
    r_v0200 = _port(V0200_WEIGHTS)
    r_v0200_v9 = _port(V0200_CLUSTER_V9_SWAP_WEIGHTS)
    r_v0201 = _port(V0201_WEIGHTS)
    r_spear = _port(SPEAR_V0100_WEIGHTS)

    event_cols = [c for c in ("sniper_panic_pcr_breadth_v1", "idx_rebal_semiannual_v1", "etf_us_overnight_panic_c2_v1") if c in ret_df.columns]
    event_pool = simulate_shared_event_cash_pool(ret_df[event_cols]) if event_cols else {}

    v0100_cols = [c for c in V0100_WEIGHTS if c in ret_df.columns]
    v0200_cols = [c for c in V0200_WEIGHTS if c in ret_df.columns]
    v0201_cols = [c for c in V0201_WEIGHTS if c in ret_df.columns]
    return {
        "v0100": {
            "perf": compute_perf_metrics(r_v0100),
            "diversification": compute_corr_and_neff(ret_df[v0100_cols]),
        },
        "v0200_cand": {
            "perf": compute_perf_metrics(r_v0200),
            "diversification": compute_corr_and_neff(ret_df[v0200_cols]),
            "bootstrap_p_sr_gt_v0100": block_bootstrap_sharpe_prob(r_v0200, r_v0100),
        },
        "v0200_cluster_v9_swap": {
            "perf": compute_perf_metrics(r_v0200_v9),
            "bootstrap_p_sr_gt_v0100": block_bootstrap_sharpe_prob(r_v0200_v9, r_v0100),
        },
        "v0201": {
            "perf": compute_perf_metrics(r_v0201),
            "diversification": compute_corr_and_neff(ret_df[v0201_cols]),
            "bootstrap_p_sr_gt_v0100": block_bootstrap_sharpe_prob(r_v0201, r_v0100),
            "bootstrap_p_sr_gt_v0200": block_bootstrap_sharpe_prob(r_v0201, r_v0200),
        },
        "spear_v0100_static": {
            "perf": compute_perf_metrics(r_spear),
            "bootstrap_p_sr_gt_v0201": block_bootstrap_sharpe_prob(r_spear, r_v0201),
        },
        "shared_event_cash_pool": event_pool,
    }


def run_smoke() -> dict[str, Any]:
    from short_alpha_admission_extensions.config import ConfigCatalog

    for pid in ("live_attack_v0100", "live_attack_v0200_cand", "live_attack_v0201"):
        cfg = ConfigCatalog.run_config(pid, project_root=PROJECT_ROOT)
        tot = sum(float(a.allocation) for a in cfg.allocations if a.enabled and float(a.allocation) > 0)
        assert abs(tot - 0.90) < 1e-9, f"{pid} active weight sum {tot} != 0.90"

    rng = np.random.default_rng(20261220)
    dates = pd.bdate_range("2024-03-01", periods=300)
    n = len(dates)
    synth = pd.DataFrame(
        {
            "csi500_micro_brar_gate_30d_v1": rng.normal(0.0005, 0.013, n),
            "small_val_lowvol_rev_20d_v1": rng.normal(0.0004, 0.013, n),
            "structure_repair_buf_v1": rng.normal(0.0003, 0.014, n),
            "csi500_ind_pv_val_20d_v1": rng.normal(0.0003, 0.012, n),
            "right_trend_quality_mom_20d_v1": rng.normal(0.0006, 0.014, n),
            "linear_trend_momentum_v1": np.where(rng.random(n) < 0.20, rng.normal(0.0030, 0.015, n), 0.0),
            "true_sue_v1": rng.normal(0.0005, 0.012, n),
            "alpha_governor_cluster_v9": rng.normal(0.0006, 0.011, n),
            "sniper_panic_pcr_breadth_v1": np.where(rng.random(n) < 0.22, rng.normal(0.0035, 0.016, n), 0.0),
            "idx_rebal_semiannual_v1": np.where(rng.random(n) < 0.08, rng.normal(0.0040, 0.012, n), 0.0),
            "etf_us_overnight_panic_c2_v1": np.where(rng.random(n) < 0.10, rng.normal(0.0030, 0.013, n), 0.0),
        },
        index=dates,
    )
    report = evaluate_battle(synth)
    assert report["shared_event_cash_pool"]["avg_active_utilization"] > 0.10
    return {"status": "SMOKE_PASS", "battle": report}


def main() -> int:
    parser = argparse.ArgumentParser(description="Local battle runner for atk_v0100 vs atk_v0200_cand + Shared Event Cash Pool")
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--run-local", action="store_true", help="Run local admission replay for v0100 and v0200_cand")
    parser.add_argument("--start", default="2024-03-01")
    parser.add_argument("--end", default=None)
    parser.add_argument("--bundle-v0100", default=None)
    parser.add_argument("--bundle-v0200", default=None)
    parser.add_argument("--bundle-v0201", default=None)
    parser.add_argument("--daily-returns-csv", default=None, help="Optional CSV of per-engine daily returns (trade_date index)")
    args = parser.parse_args()

    if args.smoke:
        print(json.dumps(run_smoke(), ensure_ascii=False, indent=2))
        return 0

    if args.run_local:
        from short_alpha_admission.cli import main as cli_main

        for pid in ("live_attack_v0100", "live_attack_v0200_cand", "live_attack_v0201"):
            cmd = ["admission", "--profile", pid, "--start", args.start]
            if args.end:
                cmd.extend(["--end", args.end])
            rc = int(cli_main(cmd) or 0)
            if rc != 0:
                return rc
        print("Local replays completed; pass --bundle-v0100 and --bundle-v0200 to evaluate head-to-head.")
        return 0

    if args.daily_returns_csv:
        df = pd.read_csv(args.daily_returns_csv, index_col=0, parse_dates=True)
        print(json.dumps(evaluate_battle(df), ensure_ascii=False, indent=2))
        return 0

    frames: list[pd.DataFrame] = []
    for b in (args.bundle_v0100, args.bundle_v0200, args.bundle_v0201):
        if not b:
            continue
        p = Path(b) / "strategy_daily_returns.parquet"
        if not p.is_file():
            raise FileNotFoundError(f"Missing {p}")
        df = pd.read_parquet(p)
        if "trade_date" in df.columns:
            df = df.set_index("trade_date")
        frames.append(df)
    if not frames:
        raise ValueError("Pass --smoke, --run-local, or --bundle-v0100/--bundle-v0200.")
    merged = pd.concat(frames, axis=1)
    merged = merged.loc[:, ~merged.columns.duplicated()]
    print(json.dumps(evaluate_battle(merged), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
