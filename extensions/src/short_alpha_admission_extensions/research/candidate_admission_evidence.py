"""Admission replay metrics, Gate 3 dispersion, and overlap reports for live candidates."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from short_alpha_admission.review.artifact_names import review_artifact_filename
from short_alpha_admission.review.overlap import overlap_risk_board
from short_alpha_admission_extensions.research.pure_alpha_gate import (
    GateSeries,
    evaluate_gate,
    residual_dispersion,
    strip_accounting_columns,
    weekly_turnover,
    _compound,
)


IND_NEUTRAL_QCF_ADMISSION_PROFILE = "ind_neutral_quality_cashflow_admission"
IND_NEUTRAL_QCF_CANDIDATE_ID = "ind_neutral_quality_cashflow_20d_v1"


@dataclass(frozen=True)
class PeriodSlice:
    label: str
    start: str
    end: str


DEFAULT_PERIODS: tuple[PeriodSlice, ...] = (
    PeriodSlice("research", "2021-01-01", "2022-12-31"),
    PeriodSlice("validation", "2023-01-01", "2024-06-30"),
    PeriodSlice("lockbox", "2024-07-01", "2026-12-31"),
    PeriodSlice("admission_window", "2024-03-01", "2026-12-07"),
)


def live_low_turnover_active_strategy_ids(project_root: Path) -> tuple[str, ...]:
    from short_alpha_admission.plugins.configs import run_config

    cfg = run_config("live_low_turnover_v1", project_root=project_root)
    return tuple(a.strategy_id for a in cfg.allocations if a.allocation > 0)


def admission_run_dir(project_root: Path, run_id: str) -> Path:
    return project_root / "var" / "short_alpha_review" / "runs" / run_id


def load_standalone_daily(run_dir: Path) -> pd.DataFrame:
    path = run_dir / "standalone_strategy_daily_pnl.parquet"
    if not path.is_file():
        raise FileNotFoundError(f"missing admission artifact: {path}")
    daily = pd.read_parquet(path)
    daily["trade_date"] = pd.to_datetime(daily["trade_date"])
    return daily


def load_standalone_holdings(run_dir: Path) -> pd.DataFrame:
    path = run_dir / "standalone_holdings.parquet"
    if not path.is_file():
        return pd.DataFrame()
    holdings = pd.read_parquet(path)
    holdings["trade_date"] = pd.to_datetime(holdings["trade_date"])
    return holdings


def load_overlap_board(run_dir: Path) -> pd.DataFrame:
    path = run_dir / review_artifact_filename("overlap_risk_board")
    if path.is_file():
        return pd.read_csv(path)
    return pd.DataFrame()


def _filter_scenario(daily: pd.DataFrame, scenario_id: str | None) -> pd.DataFrame:
    if scenario_id is None or "scenario_id" not in daily.columns:
        return daily.copy()
    return daily.loc[daily["scenario_id"].astype(str).eq(scenario_id)].copy()


def _slice(daily: pd.DataFrame, start: str, end: str) -> pd.DataFrame:
    left, right = pd.Timestamp(start), pd.Timestamp(end)
    return daily.loc[daily["trade_date"].between(left, right, inclusive="both")].copy()


def _candidate_frame(
    daily: pd.DataFrame,
    candidate_id: str,
    scenario_id: str | None,
) -> pd.DataFrame:
    sub = _filter_scenario(daily, scenario_id)
    sub = sub.loc[sub["strategy_id"].astype(str).eq(candidate_id)].sort_values("trade_date")
    if sub.empty:
        raise ValueError(f"no daily PnL rows for candidate {candidate_id}")
    return sub


def _engine_returns_wide(
    daily: pd.DataFrame,
    engine_ids: tuple[str, ...],
    scenario_id: str | None,
) -> pd.DataFrame:
    sub = _filter_scenario(daily, scenario_id)
    sub = sub.loc[sub["strategy_id"].astype(str).isin(engine_ids)]
    if sub.empty:
        return pd.DataFrame()
    wide = sub.pivot_table(index="trade_date", columns="strategy_id", values="net_return", aggfunc="sum")
    return wide.sort_index()


def _benchmark_frame(daily: pd.DataFrame, scenario_id: str | None) -> pd.DataFrame:
    sub = _filter_scenario(daily, scenario_id)
    if "benchmark_return" not in sub.columns:
        return pd.DataFrame()
    bench = (
        sub.drop_duplicates("trade_date")
        .set_index("trade_date")[["benchmark_return"]]
        .rename(columns={"benchmark_return": "csi1000"})
        .sort_index()
    )
    return bench


def period_metrics(daily_row: pd.DataFrame) -> dict[str, Any]:
    rets = pd.to_numeric(daily_row["net_return"], errors="coerce").fillna(0.0)
    turnover = pd.to_numeric(
        daily_row.get("gross_turnover", daily_row.get("one_way_turnover", 0.0)),
        errors="coerce",
    ).fillna(0.0)
    active = pd.to_numeric(daily_row.get("active_positions", 0.0), errors="coerce").fillna(0.0)
    invested_days = int((active > 0).sum())
    return {
        "trading_days": int(len(daily_row)),
        "invested_days": invested_days,
        "utilization": float(invested_days / len(daily_row)) if len(daily_row) else 0.0,
        "net_return_compound": _compound(rets),
        "weekly_turnover": weekly_turnover(turnover),
        "max_drawdown": _max_drawdown(rets),
    }


def _max_drawdown(returns: pd.Series) -> float:
    if returns.empty:
        return np.nan
    nav = (1.0 + returns).cumprod()
    dd = nav / nav.cummax() - 1.0
    return float(dd.min())


def candidate_vs_engines_gate3(
    candidate_daily: pd.DataFrame,
    daily: pd.DataFrame,
    engine_ids: tuple[str, ...],
    scenario_id: str | None,
    *,
    stress_scenario_id: str | None = None,
) -> dict[str, Any]:
    stress_scenario_id = stress_scenario_id or scenario_id
    cand = _candidate_frame(daily, str(candidate_daily["strategy_id"].iloc[0]), stress_scenario_id)
    stress_ret = cand.set_index("trade_date")["net_return"]
    engines = _engine_returns_wide(daily, engine_ids, stress_scenario_id)
    benchmarks = _benchmark_frame(daily, stress_scenario_id)
    return residual_dispersion(stress_ret, engines, benchmarks)


def candidate_overlap_pairs(
    overlap: pd.DataFrame,
    candidate_id: str,
    engine_ids: tuple[str, ...],
) -> pd.DataFrame:
    if overlap.empty:
        return overlap
    mask = (
        overlap["left_strategy_id"].astype(str).eq(candidate_id)
        & overlap["right_strategy_id"].astype(str).isin(engine_ids)
    )
    out = overlap.loc[mask].copy()
    if out.empty:
        return out
    return out.sort_values("pnl_corr", ascending=False, na_position="last")


def build_overlap_board(
    daily: pd.DataFrame,
    holdings: pd.DataFrame,
    *,
    scenario_id: str | None,
) -> pd.DataFrame:
    sub = _filter_scenario(daily, scenario_id)
    return overlap_risk_board(sub, holdings=holdings if not holdings.empty else None, cards=None)


def evaluate_candidate_gates(
    candidate_daily: pd.DataFrame,
    daily: pd.DataFrame,
    engine_ids: tuple[str, ...],
    *,
    scenario_id: str,
    stress_scenario_id: str,
    cost_bps: int,
    stress_cost_bps: int,
    factors: pd.DataFrame | None = None,
) -> dict[str, Any]:
    cand = _candidate_frame(daily, str(candidate_daily["strategy_id"].iloc[0]), scenario_id)
    stress = _candidate_frame(daily, str(candidate_daily["strategy_id"].iloc[0]), stress_scenario_id)
    engines = _engine_returns_wide(daily, engine_ids, stress_scenario_id)
    benchmarks = _benchmark_frame(daily, stress_scenario_id)
    gross = stress.set_index("trade_date")["gross_turnover"] if "gross_turnover" in stress.columns else stress["one_way_turnover"]
    return evaluate_gate(GateSeries(
        strategy_id=str(cand["strategy_id"].iloc[0]),
        asset_class="stock",
        style="resident",
        accounting="apply_execution",
        cost_bps=cost_bps,
        stress_cost_bps=stress_cost_bps,
        net_return=cand.set_index("trade_date")["net_return"],
        stress_return=stress.set_index("trade_date")["net_return"],
        gross_turnover=gross,
        engines=strip_accounting_columns(engines),
        benchmarks=strip_accounting_columns(benchmarks),
        factors=strip_accounting_columns(factors),
    ))


def analyze_admission_run(
    run_dir: Path,
    *,
    candidate_id: str,
    engine_ids: tuple[str, ...],
    primary_scenario: str = "next_vwap_20bp_2pct",
    stress_scenario: str = "next_vwap_25bp_2pct",
    periods: tuple[PeriodSlice, ...] = DEFAULT_PERIODS,
) -> dict[str, Any]:
    daily = load_standalone_daily(run_dir)
    holdings = load_standalone_holdings(run_dir)
    overlap_existing = load_overlap_board(run_dir)
    overlap = overlap_existing if not overlap_existing.empty else build_overlap_board(
        daily, holdings, scenario_id=primary_scenario,
    )
    candidate_rows = daily.loc[daily["strategy_id"].astype(str).eq(candidate_id)]
    if candidate_rows.empty:
        raise ValueError(f"candidate {candidate_id} missing from standalone daily PnL")

    period_table: dict[str, dict[str, Any]] = {}
    for period in periods:
        cand_slice = _slice(
            _candidate_frame(daily, candidate_id, primary_scenario),
            period.start,
            period.end,
        )
        period_table[period.label] = period_metrics(cand_slice) if not cand_slice.empty else {
            "trading_days": 0, "invested_days": 0, "utilization": 0.0,
            "net_return_compound": np.nan, "weekly_turnover": np.nan, "max_drawdown": np.nan,
        }

    gate3 = candidate_vs_engines_gate3(
        candidate_rows, daily, engine_ids, primary_scenario, stress_scenario_id=stress_scenario,
    )
    gate_verdict = evaluate_candidate_gates(
        candidate_rows,
        daily,
        engine_ids,
        scenario_id=primary_scenario,
        stress_scenario_id=stress_scenario,
        cost_bps=20,
        stress_cost_bps=25,
        factors=None,
    )
    pairs = candidate_overlap_pairs(overlap, candidate_id, engine_ids)
    top_corr = pairs.head(12).to_dict(orient="records") if not pairs.empty else []
    high_jaccard = []
    if not pairs.empty and "mean_position_jaccard" in pairs.columns:
        hj = pairs.loc[pd.to_numeric(pairs["mean_position_jaccard"], errors="coerce").fillna(0.0).ge(0.35)]
        high_jaccard = hj.sort_values("mean_position_jaccard", ascending=False).head(8).to_dict(orient="records")

    return {
        "run_dir": str(run_dir),
        "candidate_id": candidate_id,
        "engine_ids": list(engine_ids),
        "primary_scenario": primary_scenario,
        "stress_scenario": stress_scenario,
        "period_metrics": period_table,
        "pure_alpha_gate": gate_verdict,
        "gate3_residual_dispersion": gate3,
        "overlap_top_corr": top_corr,
        "overlap_high_jaccard": high_jaccard,
        "overlap_pair_count": int(len(pairs)),
    }


def render_evidence_markdown(report: dict[str, Any]) -> str:
    cid = report["candidate_id"]
    gate = report["pure_alpha_gate"]
    g3 = report["gate3_residual_dispersion"]
    lines = [
        f"# Admission / Lockbox 证据：`{cid}`",
        "",
        f"- **Admission run 目录**：`{report['run_dir']}`",
        f"- **主场景**：`{report['primary_scenario']}` ｜ **压力场景**：`{report['stress_scenario']}`",
        f"- **Pure-alpha 总判定**：**{gate['verdict']}**",
        f"- **Gate 3（相对 12 ACTIVE 残差相关）**：{'**PASS**' if g3.get('pass') else '**FAIL**'} "
        f"（mean={g3.get('mean')}, max={g3.get('max')}）",
        "",
        "## 分段回放（候选策略 standalone）",
        "",
        "| 区间 | 交易日 | 有持仓日 | 资金利用率 | 复利净收益 | 周双边换手 | 最大回撤 |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for label, row in report["period_metrics"].items():
        lines.append(
            f"| {label} | {row['trading_days']} | {row['invested_days']} | "
            f"{row['utilization'] * 100:.1f}% | {_pct(row['net_return_compound'])} | "
            f"{_turn(row['weekly_turnover'])} | {_pct(row['max_drawdown'])} |"
        )
    lines.extend(["", "## Pure-alpha 四门（stock / resident）", ""])
    for name, payload in gate["gates"].items():
        lines.append(f"### {name}")
        lines.append(f"```json\n{json.dumps(payload, ensure_ascii=False, indent=2, default=str)}\n```")
        lines.append("")
    lines.extend(["## Gate 3：按引擎残差相关（stress 场景）", ""])
    by_engine = g3.get("by_engine") or {}
    if by_engine:
        lines.append("| 引擎 ID | 残差相关 |")
        lines.append("| :--- | ---: |")
        for sid, corr in sorted(by_engine.items(), key=lambda item: item[1], reverse=True):
            lines.append(f"| `{sid}` | {corr:.3f} |")
    else:
        lines.append("- （无可用引擎面板）")
    lines.extend(["", "## 与 12 ACTIVE 的重叠（overlap_risk_board 子集）", ""])
    if report["overlap_top_corr"]:
        lines.append("| 对照引擎 | PnL相关(both active) | 同跌日 Jaccard | 持仓 Jaccard |")
        lines.append("| :--- | ---: | ---: | ---: |")
        for row in report["overlap_top_corr"]:
            lines.append(
                f"| `{row.get('right_strategy_id')}` | "
                f"{_num(row.get('pnl_corr'))} | {_num(row.get('same_crash_jaccard'))} | "
                f"{_num(row.get('mean_position_jaccard'))} |"
            )
    else:
        lines.append("- overlap 板为空；请确认 admission 已写完 `standalone_*` 工件。")
    if report["overlap_high_jaccard"]:
        lines.extend(["", "### 持仓重叠偏高（Jaccard ≥ 0.35）", ""])
        for row in report["overlap_high_jaccard"]:
            lines.append(
                f"- `{row.get('right_strategy_id')}`：Jaccard={_num(row.get('mean_position_jaccard'))}，"
                f"PnL相关={_num(row.get('pnl_corr'))}"
            )
    lines.append("")
    return "\n".join(lines)


def _pct(value: object) -> str:
    num = pd.to_numeric(value, errors="coerce")
    if pd.isna(num):
        return "—"
    return f"{float(num) * 100:.2f}%"


def _turn(value: object) -> str:
    num = pd.to_numeric(value, errors="coerce")
    if pd.isna(num):
        return "—"
    return f"{float(num):.2f}x"


def _num(value: object) -> str:
    num = pd.to_numeric(value, errors="coerce")
    if pd.isna(num):
        return "—"
    return f"{float(num):.3f}"


def write_evidence_bundle(
    report: dict[str, Any],
    *,
    output_dir: Path,
    import_package_dir: Path,
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    import_package_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "admission_analysis.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    (output_dir / "GATE3_OVERLAP_REPORT.md").write_text(render_evidence_markdown(report), encoding="utf-8")
    (import_package_dir / "GATE3_OVERLAP_REPORT.md").write_text(
        render_evidence_markdown(report), encoding="utf-8",
    )
    metrics = {
        "candidate_id": report["candidate_id"],
        "generated_from_run": report["run_dir"],
        "period_metrics": report["period_metrics"],
        "pure_alpha_verdict": report["pure_alpha_gate"]["verdict"],
        "gate3_pass": report["gate3_residual_dispersion"].get("pass"),
        "gate3_mean_residual_corr": report["gate3_residual_dispersion"].get("mean"),
        "gate3_max_residual_corr": report["gate3_residual_dispersion"].get("max"),
    }
    def _json_scalar(value: object) -> object:
        if isinstance(value, float) and (np.isnan(value) or np.isinf(value)):
            return None
        return value

    def _sanitize_metrics(obj: object) -> object:
        if isinstance(obj, dict):
            return {k: _sanitize_metrics(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [_sanitize_metrics(v) for v in obj]
        return _json_scalar(obj)

    (import_package_dir / "reference_metrics.json").write_text(
        json.dumps(_sanitize_metrics(metrics), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )