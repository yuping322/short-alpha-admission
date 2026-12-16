"""End-to-end v0.1.40-slim5 pure-equity real backtest, correlation audit, FPE optimization, and 38/39 head-to-head.

Usage (on a machine with local Tushare `data/` cache):
    # 1. Run v0.1.40-slim5 backtest + correlation + FPE optimization:
    PYTHONPATH=src:extensions/src:<path-to-fpe>/src:<path-to-quant-core>/src \\
      python3 scripts/run_v0140_backtest_and_fpe.py \\
        --start 2024-03-01 --end 2026-12-16 --run-id v0140_slim5_real

    # 2. One-command head-to-head comparison: v0.1.40-slim5 vs 38/39 (70% & scaled 90%) + FPE:
    PYTHONPATH=src:extensions/src:<path-to-fpe>/src:<path-to-quant-core>/src \\
      python3 scripts/run_v0140_backtest_and_fpe.py \\
        --start 2024-03-01 --end 2026-12-16 --run-id v0140_slim5_real --compare-38-39

    # 3. Reuse already-completed RunBundle(s):
    PYTHONPATH=src:extensions/src:<path-to-fpe>/src:<path-to-quant-core>/src \\
      python3 scripts/run_v0140_backtest_and_fpe.py \\
        --run-bundle var/short_alpha_review/runs/v0140_slim5_real \\
        --compare-38-39 --bundle-38 var/short_alpha_review/runs/v0138_real

    # 4. Contract smoke-test (synthetic RunBundle -> real FPE optimizer + 38/39 comparison):
    PYTHONPATH=src:extensions/src:<path-to-fpe>/src:<path-to-quant-core>/src \\
      python3 scripts/run_v0140_backtest_and_fpe.py --smoke --compare-38-39
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml

from short_alpha_admission_extensions.config import ConfigCatalog

TZ_SH = timezone(timedelta(hours=8))

# Economic role mapping for v0.1.40-slim5 pure-equity active engines (zero ETF)
V0140_ROLES: dict[str, dict[str, Any]] = {
    "csi300_low_beta_buf_v1": {
        "intended": ["PROTECTION", "DIVERSIFICATION"],
        "qualified": ["PROTECTION", "DIVERSIFICATION"],
        "max_role_budget": 0.25,
    },
    "csi300_cash_earnings_yield_buf_v1": {
        "intended": ["RETURN", "DIVERSIFICATION"],
        "qualified": ["RETURN", "DIVERSIFICATION"],
        "max_role_budget": 0.25,
    },
    "csi500_ind_pv_val_20d_v1": {
        "intended": ["RETURN"],
        "qualified": ["RETURN"],
        "max_role_budget": 0.15,
    },
    "structure_repair_buf_v1": {
        "intended": ["RETURN", "DIVERSIFICATION"],
        "qualified": ["RETURN", "DIVERSIFICATION"],
        "max_role_budget": 0.15,
    },
    "sniper_panic_pcr_breadth_v1": {
        "intended": ["PROTECTION", "DIVERSIFICATION"],
        "qualified": ["PROTECTION", "DIVERSIFICATION"],
        "max_role_budget": 0.10,
    },
}


def _perf_metrics(returns: pd.Series, annualization: int = 252) -> dict[str, float | int]:
    r = pd.to_numeric(returns, errors="coerce").dropna()
    n = int(len(r))
    if n == 0:
        return {
            "days": 0,
            "total_return_pct": 0.0,
            "cagr_pct": 0.0,
            "ann_vol_pct": 0.0,
            "sharpe": 0.0,
            "max_dd_pct": 0.0,
            "calmar": 0.0,
            "win_rate_pct": 0.0,
        }
    nav = (1.0 + r).cumprod()
    total_ret = float(nav.iloc[-1] - 1.0)
    cagr = float((1.0 + total_ret) ** (annualization / max(n, 1)) - 1.0) if (1.0 + total_ret) > 0 else -1.0
    std = float(r.std(ddof=1)) if n > 1 else 0.0
    ann_vol = std * math.sqrt(annualization)
    sharpe = (float(r.mean()) / std * math.sqrt(annualization)) if std > 1e-12 else 0.0
    peak = nav.cummax()
    dd = nav / peak - 1.0
    max_dd = float(dd.min())
    calmar = (cagr / abs(max_dd)) if abs(max_dd) > 1e-9 else 0.0
    active = r[r.abs() > 1e-12]
    win_rate = float((active > 0).mean()) if len(active) > 0 else 0.0
    return {
        "days": n,
        "total_return_pct": round(total_ret * 100.0, 2),
        "cagr_pct": round(cagr * 100.0, 2),
        "ann_vol_pct": round(ann_vol * 100.0, 2),
        "sharpe": round(sharpe, 3),
        "max_dd_pct": round(max_dd * 100.0, 2),
        "calmar": round(calmar, 3),
        "win_rate_pct": round(win_rate * 100.0, 2),
    }


def _compute_correlation_audit(ret_matrix: pd.DataFrame) -> dict[str, Any]:
    cols = list(ret_matrix.columns)
    daily_corr = ret_matrix.corr()

    # Weekly compounded returns (W-FRI)
    weekly = (1.0 + ret_matrix).resample("W-FRI").prod() - 1.0
    weekly_corr = weekly.corr()

    # Tail / downside days: worst 10% days of equal-weight stock basket
    eq_basket = ret_matrix.mean(axis=1)
    q10 = float(eq_basket.quantile(0.10))
    tail_frame = ret_matrix.loc[eq_basket <= q10]
    tail_corr = tail_frame.corr() if len(tail_frame) >= 5 else daily_corr

    n = len(cols)
    mask = ~np.eye(n, dtype=bool)
    daily_vals = daily_corr.to_numpy()[mask]
    weekly_vals = weekly_corr.to_numpy()[mask]
    tail_vals = tail_corr.to_numpy()[mask]

    eigvals = np.linalg.eigvalsh(daily_corr.fillna(0.0).to_numpy())
    eigvals = np.clip(eigvals, 0.0, None)
    eff_bets = float((eigvals.sum() ** 2) / (np.square(eigvals).sum() + 1e-12))

    pairs: list[tuple[str, str, float, float]] = []
    for i in range(n):
        for j in range(i + 1, n):
            pairs.append(
                (
                    cols[i],
                    cols[j],
                    round(float(daily_corr.iloc[i, j]), 3),
                    round(float(tail_corr.iloc[i, j]), 3),
                )
            )
    pairs.sort(key=lambda x: x[2], reverse=True)

    return {
        "mean_daily_corr": round(float(np.nanmean(daily_vals)), 3),
        "max_daily_corr": round(float(np.nanmax(daily_vals)), 3),
        "mean_weekly_corr": round(float(np.nanmean(weekly_vals)), 3),
        "mean_tail_corr": round(float(np.nanmean(tail_vals)), 3),
        "tail_days": int(len(tail_frame)),
        "effective_independent_bets": round(eff_bets, 2),
        "top_correlated_pairs": [
            {"a": a, "b": b, "daily_corr": dc, "tail_corr": tc} for a, b, dc, tc in pairs[:5]
        ],
        "lowest_correlated_pairs": [
            {"a": a, "b": b, "daily_corr": dc, "tail_corr": tc} for a, b, dc, tc in pairs[-5:]
        ],
        "daily_corr_matrix": daily_corr.round(3).to_dict(),
        "weekly_corr_matrix": weekly_corr.round(3).to_dict(),
        "tail_corr_matrix": tail_corr.round(3).to_dict(),
    }


def _write_fpe_configs(
    *,
    work_dir: Path,
    bundle_dir: Path,
    run_id: str,
    scenario_id: str,
    as_of_date: str,
    active_strategies: list[dict[str, Any]],
) -> Path:
    work_dir.mkdir(parents=True, exist_ok=True)
    known_at_str = f"{as_of_date}T23:59:59+08:00"
    decision_at_str = f"{as_of_date}T23:59:59+08:00"

    # 1. base_profile_v0140.yaml
    base_profile = {
        "profile_id": "live_pure_equity_v0140",
        "strategies": [
            {
                "strategy_id": item["strategy_id"],
                "version": item["strategy_version"],
                "allocation": item["allocation"],
            }
            for item in active_strategies
        ],
    }
    base_profile_path = work_dir / "base_profile_v0140.yaml"
    base_profile_path.write_text(yaml.safe_dump(base_profile, sort_keys=False), encoding="utf-8")

    # 2. role_evidence_v0140.yaml
    role_rows = []
    for item in active_strategies:
        sid = item["strategy_id"]
        meta = V0140_ROLES.get(
            sid,
            {"intended": ["RETURN"], "qualified": ["RETURN"], "max_role_budget": 0.15},
        )
        role_rows.append(
            {
                "strategy_id": sid,
                "eligibility_state": "ELIGIBLE",
                "intended_functions": meta["intended"],
                "qualified_functions": meta["qualified"],
                "implementation_form": "STANDALONE",
                "logic_status": "PASS",
                "empirical_status": "PASS",
                "return_sources": ["independent_oos"],
                "evidence_id": f"{run_id}:{sid}",
                "limits": {"max_role_budget": meta["max_role_budget"]},
            }
        )
    role_evidence = {
        "schema_version": "role_evidence_set/1.0",
        "known_at": known_at_str,
        "strategies": role_rows,
    }
    role_evidence_path = work_dir / "role_evidence_v0140.yaml"
    role_evidence_path.write_text(yaml.safe_dump(role_evidence, sort_keys=False), encoding="utf-8")

    # 3. strategy_budget_v0140.yaml (Pure equity 5-engine slim5, 0 ETF, 10% cash buffer)
    policy = {
        "schema_version": "portfolio_policy/1.0",
        "decision_level": "STRATEGY_BUDGET",
        "return_column": "net_return",
        "scenario_id": scenario_id,
        "annualization": 252,
        "objective": {
            "risk_aversion": 4.0,
            "tail_aversion": 0.25,
            "weight_change_penalty": 0.001,
            "uncertainty_penalty": 1.645,
            "covariance_shrinkage": 0.25,
            "cvar_alpha": 0.95,
        },
        "constraints": {
            "min_cash": 0.10,
            "max_total_allocation": 0.90,
            "default_max_strategy_weight": 0.25,
            "role_min_allocations": {
                "PROTECTION": 0.15,
                "DIVERSIFICATION": 0.20,
            },
            "role_max_allocations": {
                "RETURN": 0.80,
                "PROTECTION": 0.40,
                "DIVERSIFICATION": 0.80,
            },
        },
        "family_selection": {
            "max_combinations": 256,
            "max_versions_per_family": 4,
        },
        "selection_epsilon": 1e-6,
        "solver": {
            "method": "SLSQP",
            "max_iterations": 1000,
            "tolerance": 1e-10,
        },
    }
    policy_path = work_dir / "strategy_budget_v0140.yaml"
    policy_path.write_text(yaml.safe_dump(policy, sort_keys=False), encoding="utf-8")

    # 4. run_spec_v0140.yaml
    publish_root = work_dir / "fpe_runs"
    run_spec = {
        "schema_version": "run_spec/1.0",
        "run_id": f"fpe_{run_id}",
        "decision_at": decision_at_str,
        "known_at_cutoff": known_at_str,
        "valid_from": as_of_date,
        "decision_level": "STRATEGY_BUDGET",
        "seed": 20261216,
        "publish_root": str(publish_root.resolve()),
        "policy": str(policy_path.resolve()),
        "inputs": {
            "short_alpha_run_bundle": str(bundle_dir.resolve()),
            "role_evidence": str(role_evidence_path.resolve()),
            "base_profile": str(base_profile_path.resolve()),
        },
        "components": {
            "decision_model": {
                "plugin_id": "fpe.decision.strategy_budget",
                "plugin_version": "1.0.0",
            }
        },
    }
    run_spec_path = work_dir / "run_spec_v0140.yaml"
    run_spec_path.write_text(yaml.safe_dump(run_spec, sort_keys=False), encoding="utf-8")
    return run_spec_path


def _run_fpe_optimization(run_spec_path: Path) -> dict[str, Any]:
    try:
        from fpe.api import PortfolioEngine
    except ImportError as exc:
        return {
            "status": "skipped_fpe_not_on_pythonpath",
            "message": f"fpe package not importable ({exc}). Pass fpe/src and quant-core/src in PYTHONPATH.",
        }

    engine = PortfolioEngine()
    res = engine.optimize(run_spec_path)
    release = dict(res.portfolio_release or {})
    budgets: dict[str, float] = {}
    alloc_rows = release.get("allocations") or release.get("strategy_budgets") or []
    if isinstance(alloc_rows, dict):
        for sid, val in alloc_rows.items():
            budgets[str(sid)] = round(float(val), 4)
    else:
        for row in alloc_rows:
            if not isinstance(row, dict):
                continue
            sid = row.get("strategy_id") or row.get("id")
            if sid:
                w = row.get("allocation", row.get("weight", row.get("budget", row.get("target_weight", 0.0))))
                budgets[str(sid)] = round(float(w), 4)
    run_path = str(res.run_path) if res.run_path is not None else ""
    release_file = str(Path(run_path) / "portfolio_release.json") if run_path else ""
    return {
        "status": "ok",
        "fpe_run_dir": run_path,
        "decision_status": str(res.status),
        "decision_sha256": str(res.decision_sha256),
        "cash_weight": round(float(release.get("cash_weight", max(0.0, 1.0 - sum(budgets.values())))), 4),
        "fpe_budgets": budgets,
        "release_file": release_file,
    }


def _build_smoke_bundle(tmp_root: Path, profile_id: str = "live_pure_equity_v0140") -> Path:
    cfg = ConfigCatalog.run_config(profile_id, project_root=Path(__file__).resolve().parents[1])
    active = [a for a in cfg.allocations if a.allocation > 0]
    dates = pd.bdate_range("2024-03-01", "2026-12-15")
    rng = np.random.default_rng(20261216)

    # Correlated market + style factors to test realistic covariance & FPE optimization
    mkt = rng.normal(0.00025, 0.011, size=len(dates))
    small_minus_big = rng.normal(0.0001, 0.007, size=len(dates))
    value_factor = rng.normal(0.00018, 0.005, size=len(dates))

    style_loadings = {
        "csi300_low_beta_buf_v1": (0.45, -0.40, 0.35, 0.00018, 0.004),
        "csi300_cash_earnings_yield_buf_v1": (0.72, -0.35, 0.45, 0.00024, 0.005),
        "csi500_ind_pv_val_20d_v1": (0.85, 0.35, 0.25, 0.00030, 0.006),
        "structure_repair_buf_v1": (0.78, 0.35, 0.15, 0.00022, 0.006),
        "sniper_panic_pcr_breadth_v1": (0.15, 0.10, 0.00, 0.00028, 0.005),
        "val_lowvol_liquid_20d_v1": (0.65, -0.10, 0.40, 0.00016, 0.005),
        "sue_pead_v1": (0.75, 0.25, 0.10, 0.00018, 0.006),
        "small_val_lowvol_rev_20d_v1": (0.85, 0.55, 0.20, 0.00014, 0.007),
        "pead_profit_gap_v1": (0.72, 0.30, 0.05, 0.00014, 0.006),
        "industry_composite_rotation_v1": (0.75, 0.05, 0.15, 0.00018, 0.006),
        "regime_continuous_allocation_v1": (0.60, 0.10, 0.10, 0.00012, 0.005),
        "cgo_disposition_v1_d15": (0.78, 0.20, 0.05, 0.00016, 0.006),
    }

    rows = []
    specs_dict: dict[str, Any] = {}
    for alloc in active:
        sid = alloc.strategy_id
        b_m, b_s, b_v, alpha, idio = style_loadings.get(sid, (0.75, 0.20, 0.10, 0.00015, 0.006))
        ret = b_m * mkt + b_s * small_minus_big + b_v * value_factor + alpha + rng.normal(0.0, idio, size=len(dates))
        if sid == "sniper_panic_pcr_breadth_v1":
            idle = rng.random(len(dates)) < 0.75
            ret = np.where(idle, 0.0, ret)
        nav = np.cumprod(1.0 + ret)
        for dt, r, nv in zip(dates, ret, nav):
            rows.append(
                {
                    "trade_date": dt,
                    "strategy_id": sid,
                    "strategy_version": "v1",
                    "scenario_id": "next_vwap_15bp_2pct",
                    "net_return": float(r),
                    "nav": float(nv),
                    "gross_turnover": 0.02 if sid != "sniper_panic_pcr_breadth_v1" else 0.01,
                    "known_at": pd.Timestamp(dt).tz_localize("Asia/Shanghai") + pd.Timedelta(hours=16),
                }
            )
        specs_dict[sid] = {
            "strategy_id": sid,
            "strategy_version": "v1",
            "max_portfolio_weight": V0140_ROLES.get(sid, {}).get("max_role_budget", max(alloc.allocation, 0.10)),
            "family_id": sid,
        }

    bundle = tmp_root / f"smoke_bundle_{profile_id}"
    bundle.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(bundle / "standalone_strategy_daily_pnl.parquet", index=False)
    (bundle / "runtime_specs.json").write_text(
        json.dumps({"schema_version": "runtime_specs/1.0", "specs": specs_dict}, indent=2),
        encoding="utf-8",
    )
    (bundle / "manifest.json").write_text(
        json.dumps({"run_id": f"smoke_{profile_id}", "profile_id": profile_id}, indent=2),
        encoding="utf-8",
    )
    return bundle


def _load_profile_portfolio_series(
    bundle_dir: Path,
    profile_id: str,
    scenario_id: str,
    scale_to_weight: float | None = None,
) -> tuple[pd.Series, pd.DataFrame, str]:
    cfg = ConfigCatalog.run_config(profile_id, project_root=Path(__file__).resolve().parents[1])
    active_weights = {a.strategy_id: float(a.allocation) for a in cfg.allocations if a.allocation > 0}
    total_w = sum(active_weights.values())
    if scale_to_weight is not None and total_w > 0:
        factor = scale_to_weight / total_w
        active_weights = {k: v * factor for k, v in active_weights.items()}

    pnl = pd.read_parquet(bundle_dir / "standalone_strategy_daily_pnl.parquet")
    if scenario_id not in set(pnl["scenario_id"].astype(str).unique()):
        scenario_id = sorted(pnl["scenario_id"].astype(str).unique())[0]
    pnl = pnl[pnl["scenario_id"].astype(str).eq(scenario_id)].copy()
    pnl["trade_date"] = pd.to_datetime(pnl["trade_date"])

    active_ids = [sid for sid in active_weights if sid in set(pnl["strategy_id"].astype(str))]
    pivot = (
        pnl[pnl["strategy_id"].isin(active_ids)]
        .pivot(index="trade_date", columns="strategy_id", values="net_return")
        .reindex(columns=active_ids)
        .sort_index()
        .fillna(0.0)
    )
    w_vec = np.array([active_weights[sid] for sid in active_ids], dtype=float)
    port_ret = pd.Series(pivot.to_numpy() @ w_vec, index=pivot.index, name=profile_id)
    return port_ret, pivot, scenario_id


def _build_windows(idx: pd.DatetimeIndex) -> dict[str, pd.Series | np.ndarray]:
    return {
        "full_period": idx >= idx.min(),
        "year_2024": idx.year == 2024,
        "year_2025": idx.year == 2025,
        "ytd_2026": idx.year == 2026,
        "recent_60d": idx >= idx[max(0, len(idx) - 60)],
        "recent_20d": idx >= idx[max(0, len(idx) - 20)],
    }


def _compare_with_38_39(
    *,
    v40_ret: pd.Series,
    bundle_38: Path,
    scenario_id: str,
) -> dict[str, Any]:
    # 38 (live_low_turnover_v1) and 39 (live_low_turnover_50w_v1) share the identical 10-engine 70% stock roster.
    r38_70, _, used_scen = _load_profile_portfolio_series(bundle_38, "live_low_turnover_v1", scenario_id)
    r38_90, _, _ = _load_profile_portfolio_series(bundle_38, "live_low_turnover_v1", used_scen, scale_to_weight=0.90)

    common_idx = v40_ret.index.intersection(r38_70.index).sort_values()
    s40 = v40_ret.reindex(common_idx).fillna(0.0)
    s38_70 = r38_70.reindex(common_idx).fillna(0.0)
    s38_90 = r38_90.reindex(common_idx).fillna(0.0)
    windows = _build_windows(common_idx)

    table: dict[str, Any] = {}
    for wname, mask in windows.items():
        m40 = _perf_metrics(s40.loc[mask])
        m70 = _perf_metrics(s38_70.loc[mask])
        m90 = _perf_metrics(s38_90.loc[mask])
        table[wname] = {
            "v0140_slim5_90pct": m40,
            "v38_39_native_70pct": m70,
            "v38_39_scaled_90pct": m90,
            "delta_ret_vs_38_70pct_pp": round(m40["total_return_pct"] - m70["total_return_pct"], 2),
            "delta_ret_vs_38_90pct_pp": round(m40["total_return_pct"] - m90["total_return_pct"], 2),
            "delta_sharpe_vs_38_90pct": round(m40["sharpe"] - m90["sharpe"], 3),
        }
    return {
        "common_date_range": [common_idx.min().strftime("%Y-%m-%d"), common_idx.max().strftime("%Y-%m-%d")],
        "common_trading_days": int(len(common_idx)),
        "scenario_id_38_39": used_scen,
        "windows": table,
    }


def analyze_bundle(
    *,
    bundle_dir: Path,
    out_dir: Path,
    run_id: str,
    scenario_id: str,
    is_smoke: bool = False,
    bundle_38: Path | None = None,
) -> dict[str, Any]:
    cfg = ConfigCatalog.run_config("live_pure_equity_v0140", project_root=Path(__file__).resolve().parents[1])
    active_weights = {a.strategy_id: float(a.allocation) for a in cfg.allocations if a.allocation > 0}

    pnl = pd.read_parquet(bundle_dir / "standalone_strategy_daily_pnl.parquet")
    if scenario_id not in set(pnl["scenario_id"].astype(str).unique()):
        scenario_id = sorted(pnl["scenario_id"].astype(str).unique())[0]
    pnl = pnl[pnl["scenario_id"].astype(str).eq(scenario_id)].copy()
    pnl["trade_date"] = pd.to_datetime(pnl["trade_date"])

    active_ids = [sid for sid in active_weights if sid in set(pnl["strategy_id"].astype(str))]
    pivot = (
        pnl[pnl["strategy_id"].isin(active_ids)]
        .pivot(index="trade_date", columns="strategy_id", values="net_return")
        .reindex(columns=active_ids)
        .sort_index()
        .fillna(0.0)
    )

    last_dt = pivot.index.max()
    as_of_date = last_dt.strftime("%Y-%m-%d")

    w_vec = np.array([active_weights[sid] for sid in active_ids], dtype=float)
    port_ret = pd.Series(pivot.to_numpy() @ w_vec, index=pivot.index, name="v0140_slim5_portfolio")
    windows = _build_windows(pivot.index)

    per_strategy: dict[str, Any] = {}
    for sid in active_ids:
        sub = pnl[pnl["strategy_id"].eq(sid)]
        ann_to = (
            round(float(sub["gross_turnover"].mean() * 252.0 / 2.0), 2)
            if "gross_turnover" in sub.columns
            else None
        )
        per_strategy[sid] = {
            "initial_weight": active_weights[sid],
            "ann_one_way_turnover": ann_to,
            "windows": {wname: _perf_metrics(pivot.loc[mask, sid]) for wname, mask in windows.items()},
        }

    portfolio_windows = {wname: _perf_metrics(port_ret.loc[mask]) for wname, mask in windows.items()}
    corr_audit = _compute_correlation_audit(pivot)

    specs_raw = json.loads((bundle_dir / "runtime_specs.json").read_text(encoding="utf-8"))
    specs_map = specs_raw.get("specs", {})
    active_meta = [
        {
            "strategy_id": sid,
            "strategy_version": str(specs_map.get(sid, {}).get("strategy_version", "v1")),
            "allocation": active_weights[sid],
        }
        for sid in active_ids
    ]
    fpe_dir = out_dir / "fpe_workspace"
    run_spec_path = _write_fpe_configs(
        work_dir=fpe_dir,
        bundle_dir=bundle_dir,
        run_id=run_id,
        scenario_id=scenario_id,
        as_of_date=as_of_date,
        active_strategies=active_meta,
    )
    fpe_result = _run_fpe_optimization(run_spec_path)

    fpe_portfolio_windows = None
    if fpe_result.get("status") == "ok" and fpe_result.get("fpe_budgets"):
        fpe_w = np.array([fpe_result["fpe_budgets"].get(sid, 0.0) for sid in active_ids], dtype=float)
        fpe_port_ret = pd.Series(pivot.to_numpy() @ fpe_w, index=pivot.index, name="v0140_fpe_portfolio")
        fpe_portfolio_windows = {wname: _perf_metrics(fpe_port_ret.loc[mask]) for wname, mask in windows.items()}

    compare_block = None
    if bundle_38 is not None and bundle_38.exists():
        compare_block = _compare_with_38_39(
            v40_ret=port_ret,
            bundle_38=bundle_38,
            scenario_id=scenario_id,
        )

    report = {
        "mode": "smoke_synthetic" if is_smoke else "real_tushare_backtest",
        "profile_id": "live_pure_equity_v0140",
        "variant": "v0.1.40-slim5",
        "run_id": run_id,
        "scenario_id": scenario_id,
        "date_range": [pivot.index.min().strftime("%Y-%m-%d"), as_of_date],
        "trading_days": int(len(pivot)),
        "active_strategy_count": len(active_ids),
        "v0140_initial_portfolio": portfolio_windows,
        "v0140_fpe_portfolio": fpe_portfolio_windows,
        "head_to_head_vs_38_39": compare_block,
        "correlation_audit": corr_audit,
        "per_strategy": per_strategy,
        "fpe_optimization": fpe_result,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "v0140_backtest_fpe_report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Run v0.1.40-slim5 real backtest + correlation + FPE + 38/39 compare")
    parser.add_argument("--run-bundle", type=Path, default=None, help="Existing SAA admission RunBundle for v0.1.40")
    parser.add_argument("--compare-38-39", action="store_true", help="Also run/compare 38/39 (live_low_turnover_v1)")
    parser.add_argument("--bundle-38", type=Path, default=None, help="Existing SAA admission RunBundle for 38/39")
    parser.add_argument("--start", default="2024-03-01", help="Backtest start date (YYYY-MM-DD)")
    parser.add_argument("--end", default=datetime.now(TZ_SH).strftime("%Y-%m-%d"), help="Backtest end date")
    parser.add_argument("--run-id", default="v0140_slim5_audit", help="Run ID for admission & FPE")
    parser.add_argument("--scenario-id", default="next_vwap_15bp_2pct", help="Execution scenario ID")
    parser.add_argument("--out-dir", type=Path, default=Path("var/v0140_audit"), help="Output report directory")
    parser.add_argument("--smoke", action="store_true", help="Run end-to-end SAA->FPE smoke test on synthetic bundle")
    args = parser.parse_args()

    if args.smoke:
        with tempfile.TemporaryDirectory(prefix="v0140_smoke_") as td:
            td_path = Path(td)
            bundle = _build_smoke_bundle(td_path, "live_pure_equity_v0140")
            bundle_38 = _build_smoke_bundle(td_path, "live_low_turnover_v1") if args.compare_38_39 else None
            report = analyze_bundle(
                bundle_dir=bundle,
                out_dir=td_path / "out",
                run_id="v0140_smoke",
                scenario_id=args.scenario_id,
                is_smoke=True,
                bundle_38=bundle_38,
            )
            summary: dict[str, Any] = {
                "mode": report["mode"],
                "variant": report["variant"],
                "active_strategy_count": report["active_strategy_count"],
                "date_range": report["date_range"],
                "trading_days": report["trading_days"],
                "mean_daily_corr": report["correlation_audit"]["mean_daily_corr"],
                "mean_tail_corr": report["correlation_audit"]["mean_tail_corr"],
                "effective_independent_bets": report["correlation_audit"]["effective_independent_bets"],
                "fpe_status": report["fpe_optimization"]["status"],
                "fpe_decision_status": report["fpe_optimization"].get("decision_status"),
                "fpe_cash_weight": report["fpe_optimization"].get("cash_weight"),
                "fpe_budgets": report["fpe_optimization"].get("fpe_budgets"),
            }
            if report["head_to_head_vs_38_39"] is not None:
                summary["compare_full_period"] = report["head_to_head_vs_38_39"]["windows"]["full_period"]
            print(json.dumps(summary, indent=2, ensure_ascii=False))
            return 0 if report["fpe_optimization"]["status"] == "ok" else 1

    bundle_dir = args.run_bundle
    if bundle_dir is None:
        cmd = [
            sys.executable,
            "-m",
            "short_alpha_admission.cli",
            "admission",
            "--profile",
            "live_pure_equity_v0140",
            "--run-id",
            args.run_id,
            "--start",
            args.start,
            "--end",
            args.end,
        ]
        subprocess.run(cmd, check=True)
        bundle_dir = Path("var/short_alpha_review/runs") / args.run_id

    bundle_38 = args.bundle_38
    if args.compare_38_39 and bundle_38 is None:
        run_id_38 = f"{args.run_id}_cmp38"
        cmd_38 = [
            sys.executable,
            "-m",
            "short_alpha_admission.cli",
            "admission",
            "--profile",
            "live_low_turnover_v1",
            "--run-id",
            run_id_38,
            "--start",
            args.start,
            "--end",
            args.end,
        ]
        subprocess.run(cmd_38, check=True)
        bundle_38 = Path("var/short_alpha_review/runs") / run_id_38

    report = analyze_bundle(
        bundle_dir=bundle_dir,
        out_dir=args.out_dir,
        run_id=args.run_id,
        scenario_id=args.scenario_id,
        is_smoke=False,
        bundle_38=bundle_38,
    )
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
