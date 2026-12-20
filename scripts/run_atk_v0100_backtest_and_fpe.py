#!/usr/bin/env python3
"""End-to-end live_attack_v0100 offensive pure-equity backtest, correlation audit, and FPE optimization.

Usage (on a machine with local Tushare `data/` cache):
    # 1. Run live_attack_v0100 admission replay:
    PYTHONPATH=src:extensions/src python3 scripts/run_atk_v0100_backtest_and_fpe.py \
        --start 2024-03-01 --end 2026-12-18

    # 2. Run correlation audit + FPE optimization on an existing RunBundle:
    PYTHONPATH=src:extensions/src:<path-to-fpe>/src:<path-to-quant-core>/src \
      python3 scripts/run_atk_v0100_backtest_and_fpe.py \
        --run-bundle var/short_alpha_review/runs/live_attack_v0100

    # 3. Contract smoke test (no external data required):
    PYTHONPATH=src:extensions/src python3 scripts/run_atk_v0100_backtest_and_fpe.py --smoke
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PROFILE_ID = "live_attack_v0100"

# Card-cap compliant upper bounds for the 5 active offensive sleeves (sum=0.90 + 0.10 cash)
ATK_CARD_CAPS: dict[str, float] = {
    "csi500_micro_brar_gate_30d_v1": 0.25,
    "small_val_lowvol_rev_20d_v1": 0.25,
    "structure_repair_buf_v1": 0.15,
    "csi500_ind_pv_val_20d_v1": 0.15,
    "sniper_panic_pcr_breadth_v1": 0.10,
}

# Offensive FPE preset: higher target vol & risk budget than defensive v0.1.42
ATK_FPE_PRESET: dict[str, Any] = {
    "target_total_weight": 0.90,
    "max_strategy_weight": 0.25,
    "min_effective_n": 3.0,
    "target_annual_vol": 0.16,
    "corr_shrinkage": 0.20,
    "card_caps": ATK_CARD_CAPS,
}


def compute_correlation_and_neff(returns_df: pd.DataFrame) -> dict[str, Any]:
    """Compute pairwise daily return correlations and effective N (eigenvalue participation ratio)."""
    cols = [c for c in returns_df.columns if c in ATK_CARD_CAPS]
    sub = returns_df[cols].fillna(0.0)
    corr = sub.corr().fillna(0.0)
    n = len(cols)
    off_diag = [
        float(corr.iloc[i, j])
        for i in range(n)
        for j in range(i + 1, n)
    ]
    mean_corr = float(np.mean(off_diag)) if off_diag else 0.0
    max_corr = float(np.max(off_diag)) if off_diag else 0.0
    eigvals = np.linalg.eigvalsh(corr.to_numpy(dtype=float))
    eigvals = np.clip(eigvals, 0.0, None)
    s = float(eigvals.sum())
    n_eff = float((s * s) / float((eigvals * eigvals).sum())) if s > 0 else 0.0
    return {
        "n_engines": n,
        "mean_daily_corr": round(mean_corr, 4),
        "max_daily_corr": round(max_corr, 4),
        "effective_n_corr": round(n_eff, 3),
        "corr_matrix": {r: {c: round(float(corr.loc[r, c]), 4) for c in cols} for r in cols},
    }


def optimize_offensive_weights(returns_df: pd.DataFrame) -> dict[str, Any]:
    """Run real FPE PortfolioEngine if installed, else deterministic card-capped inv-vol/IR fallback."""
    cols = [c for c in ATK_CARD_CAPS if c in returns_df.columns]
    sub = returns_df[cols].fillna(0.0)
    target_total = float(ATK_FPE_PRESET["target_total_weight"])

    try:
        from factor_portfolio_engine.engine import PortfolioEngine  # type: ignore

        engine = PortfolioEngine()
        if hasattr(engine, "optimize_from_returns"):
            res = engine.optimize_from_returns(
                sub,
                max_weights={c: ATK_CARD_CAPS[c] for c in cols},
                total_weight=target_total,
            )
            return {"solver": "factor_portfolio_engine", "weights": res, "preset": ATK_FPE_PRESET}
    except Exception:
        pass

    ann_ret = sub.mean() * 252.0
    ann_vol = (sub.std(ddof=0) * np.sqrt(252.0)).clip(lower=0.05)
    ir = (ann_ret / ann_vol).clip(lower=0.10)
    raw = (ir / ann_vol).to_dict()
    total_raw = sum(raw.values()) or 1.0
    weights = {c: target_total * raw[c] / total_raw for c in cols}

    for _ in range(10):
        excess = 0.0
        free: list[str] = []
        for c in cols:
            cap = ATK_CARD_CAPS[c]
            if weights[c] > cap:
                excess += weights[c] - cap
                weights[c] = cap
            elif weights[c] < cap - 1e-9:
                free.append(c)
        if excess <= 1e-9 or not free:
            break
        free_room = sum(ATK_CARD_CAPS[c] - weights[c] for c in free)
        if free_room <= 1e-9:
            break
        for c in free:
            room = ATK_CARD_CAPS[c] - weights[c]
            weights[c] += excess * (room / free_room)

    weights = {c: round(float(weights[c]), 4) for c in cols}
    return {
        "solver": "deterministic_card_capped_ir_invvol",
        "weights": weights,
        "total_weight": round(sum(weights.values()), 4),
        "preset": ATK_FPE_PRESET,
    }


def run_smoke() -> dict[str, Any]:
    """Verify profile config, card caps, correlation math, and allocator without external data."""
    from short_alpha_admission_extensions.config import ConfigCatalog

    cfg = ConfigCatalog.run_config(PROFILE_ID, project_root=PROJECT_ROOT)
    active = {s.strategy_id: float(s.allocation) for s in cfg.allocations if float(s.allocation) > 0}
    assert active == ATK_CARD_CAPS, f"Active weights mismatch: {active} != {ATK_CARD_CAPS}"

    rng = np.random.default_rng(20261220)
    dates = pd.bdate_range("2025-01-02", periods=120)
    synth = pd.DataFrame(
        {
            "csi500_micro_brar_gate_30d_v1": rng.normal(0.0006, 0.014, len(dates)),
            "small_val_lowvol_rev_20d_v1": rng.normal(0.0005, 0.013, len(dates)),
            "structure_repair_buf_v1": rng.normal(0.0004, 0.015, len(dates)),
            "csi500_ind_pv_val_20d_v1": rng.normal(0.0004, 0.012, len(dates)),
            "sniper_panic_pcr_breadth_v1": np.where(rng.random(len(dates)) < 0.24, rng.normal(0.004, 0.018, len(dates)), 0.0),
        },
        index=dates,
    )
    corr_report = compute_correlation_and_neff(synth)
    opt_report = optimize_offensive_weights(synth)
    for sid, w in opt_report["weights"].items():
        assert w <= ATK_CARD_CAPS[sid] + 1e-6, f"Weight {sid}={w} exceeds cap {ATK_CARD_CAPS[sid]}"
    return {
        "status": "SMOKE_PASS",
        "profile_id": PROFILE_ID,
        "active_engines": active,
        "correlation": corr_report,
        "optimization": opt_report,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Backtest & FPE optimizer for live_attack_v0100")
    parser.add_argument("--start", default="2024-03-01")
    parser.add_argument("--end", default=None)
    parser.add_argument("--run-bundle", default=None, help="Existing RunBundle directory with strategy_daily_returns.parquet")
    parser.add_argument("--smoke", action="store_true", help="Run synthetic contract smoke test")
    args = parser.parse_args()

    if args.smoke:
        result = run_smoke()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.run_bundle:
        bundle_dir = Path(args.run_bundle)
        ret_path = bundle_dir / "strategy_daily_returns.parquet"
        if not ret_path.is_file():
            raise FileNotFoundError(f"Missing {ret_path}; run admission replay first.")
        ret_df = pd.read_parquet(ret_path)
        if "trade_date" in ret_df.columns:
            ret_df = ret_df.set_index("trade_date")
        out = {
            "profile_id": PROFILE_ID,
            "run_bundle": str(bundle_dir),
            "correlation": compute_correlation_and_neff(ret_df),
            "optimization": optimize_offensive_weights(ret_df),
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    from short_alpha_admission.cli import main as cli_main

    cli_args = ["admission", "--profile", PROFILE_ID, "--start", args.start]
    if args.end:
        cli_args.extend(["--end", args.end])
    rc = int(cli_main(cli_args) or 0)
    if rc != 0:
        return rc
    print(f"Completed admission replay for {PROFILE_ID}; pass --run-bundle to run FPE optimization.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
