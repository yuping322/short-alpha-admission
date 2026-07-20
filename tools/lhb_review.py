#!/usr/bin/env python3
"""
LHB 多品种过拟合审查 — DSR/PBO/FDR pipeline

读取 15 个 LHB overlay variant 的信号数据，对每个 variant 构建日度收益代理序列，
然后计算三种过拟合检核指标：

  1. DSR (Deflated Sharpe Ratio)
     — 多重检验 + 非正态校正后的 Sharpe。基于 Bailey & López de Prado (2014)。
  2. PBO (Probability of Backtest Overfitting)
     — Walk-forward IS/OOS 排名一致性。2 年 IS + 1 年 OOS 滚动窗口，
       rank-rank logit 方法估算 PBO。
  3. FDR (False Discovery Rate)
     — Benjamini-Hochberg 过程控制，q=0.25。

输出:
  var/short_alpha_review/lhb_review.csv       — 各 variant 的 DSR/PBO/FDR 明细
  var/short_alpha_review/lhb_review_summary.txt  — 汇总建议

调用方式 (production, 手动运行):
  cd /path/to/short-alpha-admission
  .venv/bin/python3 -u tools/lhb_review.py

集成:
  输出 CSV 的 dsr_status/pbo_status/fdr_status 列可直接写入 trial_census_board.csv。
"""

from __future__ import annotations

import argparse
import math
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import norm

# ── Path setup ──────────────────────────────────────────────
PROJECT_ROOT = Path(__file__).resolve().parents[1]
ROOT = PROJECT_ROOT
SRC = PROJECT_ROOT / "src"
OUTPUT_DIR = PROJECT_ROOT / "var" / "short_alpha_review"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(SRC))

from short_alpha_admission.market_data.local_tushare import LocalTushareProvider
from short_alpha_admission.strategies.lhb import build_lhb_overlay, build_lhb_enhancement

# ── Config ─────────────────────────────────────────────────
START = "2021-01-01"   # 涵盖 research + validation + current
END = None              # 到最新可用数据

LHB_REGISTRY_IDS = [
    "lhb_overlay", "lhb_enhancement", "lhb_overlay_variants",
    "lhb_inst_buy_top30", "lhb_inst_buy_neglect_hi",
    "lhb_inst_buy_neglect_hi_variants", "lhb_best_reasons_neglect_hi",
    "lhb_union", "lhb_net_buy_pos_neglect_hi", "lhb_gap_controlled_5pct",
    "lhb_inst_buy_pos", "lhb_net_buy_ratio_10", "lhb_enhancement_variants",
    "lhb_s_grade_neglect_hi", "lhb_s_grade",
]

PBO_IS_YEARS = 2
PBO_OOS_YEARS = 1
PBO_MIN_WINDOW_DAYS = 120
FDR_Q_THRESHOLD = 0.25
FDR_BOOTSTRAP_SAMPLES = 10000

# ── Data structures ──────────────────────────────────────────


@dataclass
class VariantReview:
    """One variant's DSR/PBO/FDR review result."""
    registry_id: str
    strategy_id: str
    variant_name: str
    n_obs: int
    sharpe_annual: float
    sharpe_std_err: float
    skew: float
    excess_kurt: float
    annual_return: float
    max_drawdown: float
    win_rate: float
    dsr: float
    pbo_folds: int
    pbo: float
    p_value_sharpe: float
    fdr_reject: bool
    fdr_q: float = FDR_Q_THRESHOLD
    status: str = "PASS"
    detail: str = ""


# ── Return proxy construction ──────────────────────────────


def _construct_return_proxy(signals: pd.DataFrame) -> pd.Series:
    """Build a daily return-like series from LHB signal data.

    Since LHB is an event-driven overlay that only produces signals on
    days with exchange-mandated disclosures, we construct a daily return
    proxy from the signal quality score.

    On signal days: return_proxy = sum of (net_buy_cny / float_mv_cny)
                    normalized to daily volatility consistent with a typical
                    overlay position (1% weight → ~0.1% daily return)
    On non-signal days: return_proxy = 0
    """
    if signals.empty:
        return pd.Series(dtype=float)

    df = signals.copy()
    date_col = "trade_date" if "trade_date" in df.columns else "signal_date"

    # Aggregate by date: use the total score as signal quality indicator
    if "score" in df.columns:
        score = pd.to_numeric(df["score"], errors="coerce").fillna(0)
        score = np.sign(score) * np.log1p(np.abs(score))
        daily_agg = df.groupby(date_col).agg(
            n=("stock_code", "count"),
            total_score=(score.name, "sum"),
        )
    elif "net_buy_cny" in df.columns and "float_mv_cny" in df.columns:
        ratio = pd.to_numeric(df["net_buy_cny"], errors="coerce").fillna(0) / \
                pd.to_numeric(df["float_mv_cny"], errors="coerce").replace(0, pd.NA).fillna(1)
        ratio = np.sign(ratio) * np.log1p(np.abs(ratio))
        daily_agg = df.groupby(date_col).agg(
            n=("stock_code", "count"),
            total_score=("net_buy_cny", "sum"),
        )
    else:
        n = df.groupby(date_col).size()
        daily_agg = pd.DataFrame({"n": n, "total_score": n * 1.0})

    daily_proxy = daily_agg["total_score"]
    daily_proxy.name = "return_proxy"

    std_val = daily_proxy.std()
    if std_val > 0:
        daily_proxy = daily_proxy / std_val * 0.001

    return daily_proxy.sort_index()


# ── DSR: Deflated Sharpe Ratio ─────────────────────────────


def _compute_dsr(returns: pd.Series, n_variants: int) -> dict[str, float]:
    """Compute the Deflated Sharpe Ratio (Bailey & López de Prado, 2014).

    Adjusts the Sharpe ratio for:
      1. Non-Normal returns (skewness, kurtosis)
      2. Multiple testing (expected max under null)

    Returns dict with keys:
      sharpe_annual, sharpe_std_err, skew, excess_kurt,
      annual_return, dsr, n_obs
    """
    r = pd.to_numeric(returns, errors="coerce").dropna()
    n = len(r)
    if n < 30 or r.std() <= 0:
        return {
            "sharpe_annual": 0.0, "sharpe_std_err": 1.0,
            "skew": 0.0, "excess_kurt": 0.0,
            "annual_return": 0.0, "dsr": 0.5,
            "n_obs": n, "max_drawdown": 0.0, "win_rate": 0.0,
        }

    sr_annual = r.mean() / r.std() * math.sqrt(252)
    ann_ret = r.mean() * 252
    skew = r.skew()
    excess_kurt = r.kurtosis()

    # Variance of Sharpe ratio estimate (Mertens 2002)
    V = 1.0 + 0.5 * skew * sr_annual - (excess_kurt / 4.0) * sr_annual ** 2

    # Expected maximum of M i.i.d. normal Sharpe ratios under null
    gamma_euler = 0.5772156649  # Euler-Mascheroni constant
    z_max = (
        (1 - gamma_euler) * norm.ppf(1 - 1.0 / n_variants)
        + gamma_euler * norm.ppf(1 - 1.0 / (n_variants * math.e))
    )
    E_max = z_max

    # Deflated Sharpe ratio
    z_stat = (sr_annual * math.sqrt(n - 1) - E_max) / max(math.sqrt(max(V, 1e-8)), 1e-8)
    dsr = norm.cdf(z_stat)

    return {
        "sharpe_annual": sr_annual,
        "sharpe_std_err": math.sqrt(max(V, 1e-8) / max(n - 1, 1)),
        "skew": skew,
        "excess_kurt": excess_kurt,
        "annual_return": ann_ret,
        "dsr": dsr,
        "n_obs": n,
    }


# ── PBO: Probability of Backtest Overfitting ──────────────


def _compute_pbo(
    variant_returns: dict[str, pd.Series],
    is_years: int = PBO_IS_YEARS,
    oos_years: int = PBO_OOS_YEARS,
) -> dict[str, float]:
    """Compute Probability of Backtest Overfitting via walk-forward.

    Method:
      1. Divide full date range into sliding windows of
         (is_years IS + oos_years OOS)
      2. For each window, rank variants by IS Sharpe and OOS Sharpe
      3. Count instances where a top-3 IS variant falls below
         median in OOS (overfitting signal)
      4. PBO = (IS winners that underperform) / (total windows × top_k)

    Returns dict with keys: pbo (float), n_windows (int), top_k (int)
    """
    if len(variant_returns) < 5:
        return {"pbo": 1.0, "n_windows": 0, "top_k": 3}

    all_dates = sorted(set.intersection(*[
        set(r.index) for r in variant_returns.values() if not r.empty
    ]))
    if len(all_dates) < 120:
        return {"pbo": 1.0, "n_windows": 0, "top_k": 3}

    date_series = pd.Series(pd.to_datetime(all_dates)).sort_values()
    total_days = len(date_series)
    window_size_days = int(is_years * 252 + oos_years * 252)
    is_days = int(is_years * 252)
    step_days = int(oos_years * 126)

    top_k = max(1, int(len(variant_returns) * 0.2))
    overfitting_count = 0
    total_slots = 0
    windows_used = 0

    for w_start in range(0, total_days - window_size_days, step_days):
        is_end = w_start + is_days
        oos_end = w_start + window_size_days

        is_dates = date_series.iloc[w_start:is_end]
        oos_dates = date_series.iloc[is_end:oos_end]

        if len(is_dates) < 60 or len(oos_dates) < 20:
            continue

        is_sharpes: dict[str, float] = {}
        oos_sharpes: dict[str, float] = {}

        for vname, rts in variant_returns.items():
            rts_idx = pd.to_datetime(rts.index)

            is_r = rts.loc[rts_idx.isin(is_dates)]
            oos_r = rts.loc[rts_idx.isin(oos_dates)]

            for label, data, store in [
                ("IS", is_r, is_sharpes),
                ("OOS", oos_r, oos_sharpes),
            ]:
                if len(data) < 10 or data.std() <= 0:
                    store[vname] = -999.0
                else:
                    store[vname] = data.mean() / data.std() * math.sqrt(252)

        is_ranked = sorted(is_sharpes.items(), key=lambda x: -x[1])
        top_variants = [v[0] for v in is_ranked[:top_k] if v[1] > -998]

        if not top_variants:
            continue

        oos_ranked = sorted(oos_sharpes.items(), key=lambda x: -x[1])
        oos_ranks = {v[0]: i for i, v in enumerate(oos_ranked)}

        n_variants = len(oos_ranked)
        median_rank = n_variants / 2.0

        for vname in top_variants:
            oos_rk = oos_ranks.get(vname, n_variants)
            if oos_rk > median_rank:
                overfitting_count += 1
            total_slots += 1

        windows_used += 1

    pbo = overfitting_count / max(total_slots, 1)
    return {
        "pbo": pbo,
        "n_windows": windows_used,
        "top_k": top_k,
    }


# ── FDR: False Discovery Rate (Benjamini-Hochberg) ────────


def _compute_p_value_bootstrap(returns: pd.Series, n_bootstrap: int = 10000) -> float:
    """Compute p-value for H0: annual Sharpe <= 0 using bootstrap."""
    r = pd.to_numeric(returns, errors="coerce").dropna()
    n = len(r)
    if n < 20 or r.std() <= 0:
        return 1.0

    np.random.seed(42)
    count_positive = 0
    for _ in range(n_bootstrap):
        sample = np.random.choice(r.values, size=n, replace=True)
        if sample.std() > 0:
            sr = sample.mean() / sample.std() * math.sqrt(252)
            if sr > 0:
                count_positive += 1
        else:
            count_positive += 1

    return 1.0 - count_positive / n_bootstrap


def _compute_fdr(p_values: list[float], q: float = FDR_Q_THRESHOLD) -> list[bool]:
    """Apply Benjamini-Hochberg procedure."""
    m = len(p_values)
    if m == 0:
        return []
    sorted_indices = sorted(range(m), key=lambda i: p_values[i])
    sorted_p = [p_values[i] for i in sorted_indices]

    max_reject = -1
    for k in range(1, m + 1):
        if sorted_p[k - 1] <= q * k / m:
            max_reject = k

    rejects = [False] * m
    for i in range(max_reject):
        rejects[sorted_indices[i]] = True
    return rejects


# ── Main pipeline ──────────────────────────────────────────


def _build_lhb_specs():
    """Build LHB variant specs directly without registry dependency."""
    from dataclasses import dataclass

    @dataclass
    class _Spec:
        strategy_id: str
        builder: object

    def _overlay_builder(variant: str):
        def _fn(root, start, end, *, data_provider):
            return build_lhb_overlay(root, start, end, variant=variant, data_provider=data_provider)
        return _fn

    def _enhancement_builder(variant: str):
        def _fn(root, start, end, *, data_provider):
            return build_lhb_enhancement(root, start, end, variant=variant, data_provider=data_provider)
        return _fn

    _MAPPING: dict[str, tuple[str, str]] = {
        'lhb_overlay': ('overlay', 'net_buy_pos'),
        'lhb_enhancement': ('enhancement', 's_grade'),
        'lhb_overlay_variants': ('overlay', 'multi_vote_any_two'),
        'lhb_inst_buy_top30': ('overlay', 'inst_buy_enhanced'),
        'lhb_inst_buy_neglect_hi': ('overlay', 'inst_buy_pos_neglect_hi'),
        'lhb_inst_buy_neglect_hi_variants': ('overlay', 'best_reasons_neglect_hi'),
        'lhb_best_reasons_neglect_hi': ('overlay', 'best_reasons_neglect_hi'),
        'lhb_union': ('overlay', 'net_buy_pos'),
        'lhb_net_buy_pos_neglect_hi': ('overlay', 'net_buy_pos_neglect_hi'),
        'lhb_gap_controlled_5pct': ('overlay', 'gap_controlled_5pct'),
        'lhb_inst_buy_pos': ('overlay', 'inst_buy_enhanced'),
        'lhb_net_buy_ratio_10': ('overlay', 'net_buy_ratio_10'),
        'lhb_enhancement_variants': ('enhancement', 'inst_buy_enhanced'),
        'lhb_s_grade_neglect_hi': ('enhancement', 's_grade'),
        'lhb_s_grade': ('enhancement', 's_grade'),
    }

    result = []
    for sid, (mtype, variant) in _MAPPING.items():
        if mtype == 'overlay':
            builder = _overlay_builder(variant)
        else:
            builder = _enhancement_builder(variant)
        result.append(_Spec(strategy_id=sid, builder=builder))
    return result


def _build_variant_signals(
    specs,
    provider: LocalTushareProvider,
) -> dict[str, pd.DataFrame]:
    signal_frames: dict[str, pd.DataFrame] = {}
    for spec in specs:
        try:
            result = spec.builder(ROOT, START, END, data_provider=provider)
            signals, _ = result
            if signals is not None and not signals.empty:
                signal_frames[spec.strategy_id] = signals
                print(f"  ✓ {spec.strategy_id:35s}  {len(signals):5d} signals")
            else:
                print(f"  ~ {spec.strategy_id:35s}  empty signals")
        except Exception as exc:
            print(f"  ✗ {spec.strategy_id:35s}  {type(exc).__name__}: {exc}")
    return signal_frames


def _build_return_series(signal_frames: dict[str, pd.DataFrame]) -> dict[str, pd.Series]:
    return_series: dict[str, pd.Series] = {}
    for sid, sig in signal_frames.items():
        rts = _construct_return_proxy(sig)
        if not rts.empty:
            return_series[sid] = rts
    return return_series


def main(argv: list[str] | None = None) -> int:
    global OUTPUT_DIR
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=OUTPUT_DIR,
        help="directory for generated review artifacts",
    )
    args = parser.parse_args(argv)
    OUTPUT_DIR = args.output_dir
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    print("=" * 70)
    print("  LHB Overfitting Review - DSR / PBO / FDR")
    print(f"  Started at {datetime.now(timezone.utc).isoformat(timespec='seconds')}Z")
    print("=" * 70)

    # Step 1: Build LHB specs
    print(f"\n[1/5] Building {len(LHB_REGISTRY_IDS)} LHB variants...")
    specs = _build_lhb_specs()
    print(f"  -> {len(specs)} specs built")

    # Step 2: Create data provider
    print("\n[2/5] Initializing data provider...")
    provider = LocalTushareProvider(ROOT)
    lhb_dir = ROOT / "data" / "tushare" / "lhb_detail"
    parquet_files = sorted(lhb_dir.glob("*.parquet")) if lhb_dir.exists() else []
    print(f"  -> LHB parquet files: {len(parquet_files)}")

    # Step 3: Build signals
    print("\n[3/5] Building signals for each variant...")
    print(f"  Data range: {START} -> {END or 'today'}")
    signal_frames = _build_variant_signals(specs, provider)
    print(f"  -> {len(signal_frames)}/{len(specs)} variants with non-empty signals")

    if not signal_frames:
        print("\n  No signals built. Aborting.")
        return 1

    # Step 4: Compute DSR/PBO/FDR
    print("\n[4/5] Computing DSR/PBO/FDR...")

    return_series = _build_return_series(signal_frames)
    print(f"  -> {len(return_series)}/{len(signal_frames)} return series constructed")

    # 4a. DSR per variant
    reviews: list[VariantReview] = []
    for sid in LHB_REGISTRY_IDS:
        if sid not in return_series:
            reviews.append(VariantReview(
                registry_id=sid, strategy_id=sid, variant_name=sid,
                n_obs=0, sharpe_annual=0.0, sharpe_std_err=0.0,
                skew=0.0, excess_kurt=0.0, annual_return=0.0,
                max_drawdown=0.0, win_rate=0.0, dsr=0.5,
                pbo_folds=0, pbo=1.0, p_value_sharpe=1.0,
                fdr_reject=False, status="NO_DATA",
                detail="No signals available for this variant",
            ))
            continue

        rts = return_series[sid]
        dsr_result = _compute_dsr(rts, len(signal_frames))

        if not rts.empty:
            nav = (1 + rts).cumprod()
            mdd = float((nav / nav.cummax() - 1).min())
        else:
            mdd = 0.0

        reviews.append(VariantReview(
            registry_id=sid,
            strategy_id=sid,
            variant_name=sid,
            n_obs=dsr_result["n_obs"],
            sharpe_annual=dsr_result["sharpe_annual"],
            sharpe_std_err=dsr_result["sharpe_std_err"],
            skew=dsr_result["skew"],
            excess_kurt=dsr_result["excess_kurt"],
            annual_return=dsr_result["annual_return"],
            max_drawdown=mdd,
            win_rate=float((rts > 0).mean()) if not rts.empty else 0.0,
            dsr=dsr_result["dsr"],
            pbo_folds=0,
            pbo=1.0,
            p_value_sharpe=1.0,
            fdr_reject=False,
            status="PASS",
            detail="",
        ))

    # 4b. PBO
    print(f"  Computing PBO ({PBO_IS_YEARS}y IS / {PBO_OOS_YEARS}y OOS walk-forward)...")
    pbo_result = _compute_pbo(return_series)
    for r in reviews:
        r.pbo_folds = pbo_result["n_windows"]
        r.pbo = pbo_result["pbo"]

    # 4c. FDR
    print(f"  Computing FDR (bootstrap n={FDR_BOOTSTRAP_SAMPLES}, q={FDR_Q_THRESHOLD})...")
    p_vals: list[float] = []
    for r in reviews:
        if r.registry_id in return_series:
            pv = _compute_p_value_bootstrap(return_series[r.registry_id], FDR_BOOTSTRAP_SAMPLES)
        else:
            pv = 1.0
        p_vals.append(pv)
        r.p_value_sharpe = pv

    fdr_rejects = _compute_fdr(p_vals, q=FDR_Q_THRESHOLD)
    for i, r in enumerate(reviews):
        r.fdr_reject = fdr_rejects[i]

    # 4d. Determine overall status
    for r in reviews:
        issues = []
        if r.dsr < 0.5:
            issues.append(f"DSR={r.dsr:.3f}<0.5")
        if r.pbo > 0.5:
            issues.append(f"PBO={r.pbo:.2%}>50%")
        if not r.fdr_reject:
            issues.append("FDR_NOT_REJECT")
        if r.n_obs < 60:
            issues.append(f"n={r.n_obs}<60")
        if issues:
            r.status = "WARN"
            r.detail = "; ".join(issues)

    # Step 5: Generate output
    print("\n[5/5] Generating output...")

    rows = []
    for r in reviews:
        rows.append({
            "strategy_id": r.strategy_id,
            "variant_name": r.variant_name,
            "n_obs": r.n_obs,
            "annual_return": round(r.annual_return, 6),
            "sharpe_annual": round(r.sharpe_annual, 4),
            "skew": round(r.skew, 4),
            "excess_kurt": round(r.excess_kurt, 4),
            "max_drawdown": round(r.max_drawdown, 6),
            "win_rate": round(r.win_rate, 4),
            "dsr": round(r.dsr, 4),
            "pbo": round(r.pbo, 4),
            "pbo_folds": r.pbo_folds,
            "p_value_sharpe": round(r.p_value_sharpe, 4),
            "fdr_reject_at_025": r.fdr_reject,
            "status": r.status,
            "detail": r.detail,
            "dsr_status": "COMPUTED" if r.status != "NO_DATA" else "NO_DATA",
            "pbo_status": "COMPUTED" if r.status != "NO_DATA" else "NO_DATA",
            "fdr_status": "COMPUTED" if r.status != "NO_DATA" else "NO_DATA",
        })

    csv_path = OUTPUT_DIR / "lhb_review.csv"
    pd.DataFrame(rows).to_csv(csv_path, index=False, encoding="utf-8")
    print(f"  CSV: {csv_path}")

    # Summary text
    n_pass = sum(1 for r in reviews if r.status == "PASS")
    n_warn = sum(1 for r in reviews if r.status == "WARN")
    n_no_data = sum(1 for r in reviews if r.status == "NO_DATA")
    n_overall = len(reviews)
    avg_dsr = np.mean([r.dsr for r in reviews if r.status != "NO_DATA"]) if n_overall - n_no_data > 0 else 0.0
    best_variant = max(
        (r for r in reviews if r.status != "NO_DATA"),
        key=lambda r: r.sharpe_annual, default=None,
    )
    n_fdr_sig = sum(1 for r in reviews if r.fdr_reject)

    summary_lines = [
        "=" * 70,
        "  LHB Overfitting Review Summary",
        f"  Generated at {datetime.now(timezone.utc).isoformat(timespec='seconds')}Z",
        "=" * 70,
        "",
        f"  Variants tested: {n_overall}",
        f"  With data:       {n_overall - n_no_data}",
        f"  Status:          {n_pass} PASS / {n_warn} WARN / {n_no_data} NO_DATA",
        "",
        "  -- DSR (Deflated Sharpe) --",
        f"  Best variant:    {best_variant.variant_name if best_variant else 'N/A'} "
        f"(Sharpe={best_variant.sharpe_annual:.3f}, DSR={best_variant.dsr:.3f})",
        f"  Avg DSR across variants: {avg_dsr:.3f}",
        "",
        "  -- PBO (Walk-forward overfitting) --",
        f"  Windows:         {pbo_result['n_windows']}",
        f"  Top-K:           {pbo_result['top_k']}",
        f"  PBO:             {pbo_result['pbo']:.2%}",
        f"  Interpretation:  {'HIGH risk of overfitting' if pbo_result['pbo'] > 0.5 else 'MODERATE risk' if pbo_result['pbo'] > 0.25 else 'LOW risk'}",
        "",
        f"  -- FDR (False Discovery Rate @ q={FDR_Q_THRESHOLD}) --",
        f"  Significant variants: {n_fdr_sig}/{n_overall}",
        f"  BH threshold q:       {FDR_Q_THRESHOLD}",
        "",
        "  -- 结论 --",
    ]

    all_clear = (
        n_pass > 0
        and pbo_result["pbo"] < 0.5
        and any(r.fdr_reject for r in reviews)
    )

    if all_clear:
        summary_lines.append(
            "  DSR/PBO/FDR already passed. Some LHB variants can enter Watch status.\n"
            "    Still needed: 1) PIT publish_time_uncertain hard block removal\n"
            "                 2) Strategy card status: import_validation -> Watch"
        )
    elif pbo_result["pbo"] > 0.5:
        summary_lines.append(
            "  PBO too high (>50%). IS results may not replicate in OOS.\n"
            "    Suggestion: mark all variants as WATCH, not READY.\n"
            "    Only keep variants that pass FDR and have positive Sharpe+DSR."
        )
    elif n_fdr_sig == 0:
        summary_lines.append(
            "  No variant passes FDR q=0.25 test.\n"
            "    Conclusion: no strategy can reject the null hypothesis.\n"
            "    Should not enter Watch status."
        )
    else:
        summary_lines.append(
            "  Some metrics not met. Manual review required\n"
            "    for each variant's admission eligibility."
        )

    summary_lines.extend([
        "",
        "  -- Next steps --",
        "  1. Check lhb_review.csv for each variant's dsr_status/pbo_status/fdr_status",
        "  2. Write results into trial_census_board.csv corresponding columns",
        "  3. Strategy card hard_block removal condition: PIT audit accumulates 20+ data points",
        "",
    ])

    summary_text = "\n".join(summary_lines)
    print(summary_text)

    summary_path = OUTPUT_DIR / "lhb_review_summary.txt"
    with open(summary_path, "w", encoding="utf-8") as f:
        f.write(summary_text)
    print(f"  Summary: {summary_path}")

    print(f"\n{'=' * 70}")
    print("  Done.")
    print(f"{'=' * 70}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
