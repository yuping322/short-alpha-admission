"""Read the admission artifacts for the quality cash-flow SHADOW candidate."""

from __future__ import annotations

import json
from pathlib import Path

from short_alpha_admission.infrastructure.files import atomic_write_text
from typing import Any

import numpy as np
import pandas as pd

from short_alpha_admission.artifacts.store import write_json
from short_alpha_admission.review.overlap import overlap_risk_board

from .pure_alpha_gate import GateSeries, evaluate_gate, weekly_turnover


PRIMARY_SCENARIO = "next_vwap_20bp_2pct"
STRESS_SCENARIO = "next_vwap_25bp_2pct"
HISTORICAL_PERIODS = {
    "research": ("2021-01-01", "2022-12-31"),
    "validation": ("2023-01-01", "2024-06-30"),
    "lockbox_calendar_slice": ("2024-07-01", "2026-12-31"),
}


def _scenario_returns(rows: pd.DataFrame, scenario: str) -> pd.DataFrame:
    subset = rows.loc[rows["scenario_id"].eq(scenario)]
    if subset.empty:
        raise ValueError(f"missing standalone PnL scenario: {scenario}")
    # The workflow emits one aggregate return per strategy/scenario/date.
    # Duplicated observations must not silently count as additional PnL.
    return subset.pivot(index="trade_date", columns="strategy_id", values="net_return").sort_index()


def _candidate_pnl(daily: pd.DataFrame, candidate_id: str, scenario: str) -> pd.DataFrame:
    rows = daily.loc[daily["strategy_id"].eq(candidate_id) & daily["scenario_id"].eq(scenario)]
    if rows.empty:
        raise ValueError(f"missing standalone PnL for {candidate_id} in {scenario}")
    return rows.set_index("trade_date").sort_index()


def _metrics(daily: pd.DataFrame) -> dict[str, Any]:
    if daily.empty:
        return {"trading_days": 0}
    nav = (1.0 + daily["net_return"]).cumprod()
    return {
        "start": daily.index[0].date().isoformat(),
        "end": daily.index[-1].date().isoformat(),
        "trading_days": len(daily),
        "net_return": float(nav.iloc[-1] - 1),
        "max_drawdown": float((nav / nav.cummax().clip(lower=1.0) - 1).min()),
        "weekly_two_way_turnover": weekly_turnover(daily["gross_turnover"]),
        "annualized_one_way_turnover": float(daily["gross_turnover"].mean() * 252 / 2),
    }


def _signal_jaccard(run_dir: Path, candidate_id: str, peer_id: str) -> float | None:
    frames = []
    for strategy_id in (candidate_id, peer_id):
        path = run_dir / "strategies" / strategy_id / "standalone" / PRIMARY_SCENARIO / "signal_board.parquet"
        if not path.is_file():
            return None
        frame = pd.read_parquet(path, columns=["signal_date", "stock_code"])
        frames.append(frame.groupby("signal_date")["stock_code"].agg(set))
    candidate, peer = frames
    common_dates = candidate.index.intersection(peer.index)
    if common_dates.empty:
        return None
    return float(np.mean([
        len(candidate[date] & peer[date]) / len(candidate[date] | peer[date])
        for date in common_dates
    ]))


def _overlap(
    run_dir: Path,
    daily: pd.DataFrame,
    candidate_id: str,
    peers: tuple[str, ...],
) -> dict[str, dict]:
    ids = (candidate_id, *peers)
    primary = daily.loc[daily["scenario_id"].eq(PRIMARY_SCENARIO) & daily["strategy_id"].isin(ids)]
    path = run_dir / "standalone_holdings.parquet"
    holdings = None
    if path.is_file():
        frame = pd.read_parquet(path, columns=["scenario_id", "trade_date", "strategy_id", "stock_code", "weight"])
        holdings = frame.loc[frame["scenario_id"].eq(PRIMARY_SCENARIO) & frame["strategy_id"].isin(ids)]
    board = overlap_risk_board(primary, holdings=holdings)
    if board.empty:
        return {}
    pairs = board.loc[board["left_strategy_id"].eq(candidate_id) & board["right_strategy_id"].isin(peers)]
    ordered = pairs.sort_values("pnl_corr", ascending=False, na_position="last")
    result = ordered.set_index("right_strategy_id").to_dict(orient="index")
    for peer_id, row in result.items():
        row["signal_jaccard"] = _signal_jaccard(run_dir, candidate_id, peer_id)
    return result


def analyze_admission_run(
    run_dir: Path,
    *,
    candidate_id: str,
    engine_ids: tuple[str, ...],
    shadow_ids: tuple[str, ...] = (),
    factors: pd.DataFrame | None = None,
) -> dict[str, Any]:
    daily = pd.read_parquet(run_dir / "standalone_strategy_daily_pnl.parquet")
    daily["trade_date"] = pd.to_datetime(daily["trade_date"])
    primary_returns = _scenario_returns(daily, PRIMARY_SCENARIO)
    stress_returns = _scenario_returns(daily, STRESS_SCENARIO)
    primary = _candidate_pnl(daily, candidate_id, PRIMARY_SCENARIO)
    stress = _candidate_pnl(daily, candidate_id, STRESS_SCENARIO)
    if not primary.index.equals(stress.index):
        raise ValueError("candidate PnL dates differ between 20bp and 25bp")
    for rows in (primary, stress):
        if not np.isfinite(rows[["net_return", "gross_turnover"]].to_numpy(dtype=float)).all():
            raise ValueError("candidate PnL or gross turnover is incomplete")

    engines = stress_returns.reindex(index=stress.index, columns=engine_ids)
    primary_engines = primary_returns.reindex(index=primary.index, columns=engine_ids)
    incomplete = [
        engine_id for engine_id in engine_ids
        if not (
            np.isfinite(engines[engine_id].to_numpy(dtype=float)).all()
            and np.isfinite(primary_engines[engine_id].to_numpy(dtype=float)).all()
        )
    ]
    benchmark = stress["benchmark_return"].rename("csi1000").to_frame()
    benchmark = benchmark.replace([np.inf, -np.inf], np.nan)
    verdict = evaluate_gate(GateSeries(
        strategy_id=candidate_id,
        asset_class="stock",
        style="resident",
        accounting="apply_execution",
        cost_bps=20,
        stress_cost_bps=25,
        net_return=primary["net_return"],
        stress_return=stress["net_return"],
        gross_turnover=stress["gross_turnover"],
        engines=engines,
        benchmarks=benchmark,
        factors=factors,
    ))
    dispersion = verdict["gates"]["dispersion"]
    if incomplete or benchmark["csi1000"].isna().any():
        reasons = [f"incomplete live engine PnL: {', '.join(incomplete)}"] if incomplete else []
        if benchmark["csi1000"].isna().any():
            reasons.append("incomplete CSI1000 benchmark")
        dispersion["pass"] = False
        dispersion["reason"] = "; ".join(reasons)
        verdict["verdict"] = "FAIL"

    period_table = {"full_replay": {"primary": _metrics(primary), "stress": _metrics(stress)}}
    for label, (start, end) in HISTORICAL_PERIODS.items():
        period_table[label] = {"primary": _metrics(primary.loc[start:end]), "stress": _metrics(stress.loc[start:end])}

    comparisons = _overlap(run_dir, daily, candidate_id, (*engine_ids, *shadow_ids))
    return {
        "research_only": True,
        "run_dir": str(run_dir),
        "candidate_id": candidate_id,
        "engine_ids": list(engine_ids),
        "shadow_ids": list(shadow_ids),
        "primary_scenario": PRIMARY_SCENARIO,
        "stress_scenario": STRESS_SCENARIO,
        "period_metrics": period_table,
        "pure_alpha_gate": verdict,
        "gate3_residual_dispersion": dispersion,
        "overlap": comparisons,
        "overlap_pair_count": len(comparisons),
    }


def _format(value: float | None, fmt: str) -> str:
    return format(value, fmt) if pd.notna(value) else "—"


def _json_values(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _json_values(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_values(item) for item in value]
    if isinstance(value, float) and not np.isfinite(value):
        return None
    return value


def render_evidence_markdown(report: dict[str, Any]) -> str:
    g3 = report["gate3_residual_dispersion"]
    lines = [
        f"# 离线研究诊断 · {report['candidate_id']}",
        "",
        f"- 运行目录 `{report['run_dir']}`",
        f"- 20bp 主场景 `{report['primary_scenario']}`，25bp 压力场景 `{report['stress_scenario']}`",
        f"- 仅供研究，不能替代策略准入凭证。Pure-alpha 四项诊断 **{report['pure_alpha_gate']['verdict']}**",
        f"- 研究 Gate 3 残差分散度（{len(report['engine_ids'])} 个 ACTIVE）**{'PASS' if g3['pass'] else 'FAIL'}**，{g3['reason']}",
        f"- CSI1000 残差相关均值 {_format(g3.get('mean'), '.3f')}，最大值 {_format(g3.get('max'), '.3f')}",
        "",
        "## 分段历史回放",
        "",
        "四门基于完整回放窗口。Lockbox 行仅标示日期切片，独立样本外证据需要预先冻结。",
        "",
        "| 区间 | 场景 | 实际覆盖 | 交易日 | 净收益 | 最大回撤 | 周双边换手 | 年化单边换手 |",
        "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for label, metrics in report["period_metrics"].items():
        for scenario, row in metrics.items():
            dates = f"{row['start']} 至 {row['end']}" if row["trading_days"] else "—"
            lines.append(
                f"| {label} | {scenario} | {dates} | {row['trading_days']} | "
                f"{_format(row.get('net_return'), '.2%')} | {_format(row.get('max_drawdown'), '.2%')} | "
                f"{_format(row.get('weekly_two_way_turnover'), '.2f')} | "
                f"{_format(row.get('annualized_one_way_turnover'), '.2f')} |"
            )
    lines.extend([
        "", "## 同期策略重叠", "",
        "| 对照策略 | 成本压力下残差相关 | PnL 相关 | 同跌日 Jaccard | 持仓 Jaccard | 信号 Jaccard |",
        "| :--- | ---: | ---: | ---: | ---: | ---: |",
    ])
    correlations = g3.get("by_engine", {})
    for peer in (*report["engine_ids"], *report["shadow_ids"]):
        row = report["overlap"].get(peer, {})
        lines.append(
            f"| `{peer}` | {_format(correlations.get(peer), '.3f')} | "
            f"{_format(row.get('pnl_corr'), '.3f')} | {_format(row.get('same_crash_jaccard'), '.3f')} | "
            f"{_format(row.get('mean_position_jaccard'), '.3f')} | {_format(row.get('signal_jaccard'), '.3f')} |"
        )
    lines.extend(["", "## 四门明细", ""])
    for name, payload in report["pure_alpha_gate"]["gates"].items():
        details = json.dumps(_json_values(payload), ensure_ascii=False, indent=2, allow_nan=False)
        lines.extend([f"### {name}", "", "```json", details, "```", ""])
    return "\n".join(lines)


def write_evidence_bundle(report: dict[str, Any], *, output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    write_json(output_dir / "admission_analysis.json", _json_values(report))
    atomic_write_text(output_dir / "GATE3_OVERLAP_REPORT.md", render_evidence_markdown(report))
