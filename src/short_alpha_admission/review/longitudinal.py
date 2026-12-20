from __future__ import annotations

import html
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

from short_alpha_admission.config.runtime import PeriodSpec
from short_alpha_admission.infrastructure.files import sha256_file
from short_alpha_admission.reporting.source import RunSource
from short_alpha_admission.review.core import add_evidence_status, strategy_board, strategy_board_extended
from short_alpha_admission.review.disposition import strategy_disposition_board
from short_alpha_admission.review.health import health_check_board
from short_alpha_admission.review.lhb import lhb_diagnosis_board, lhb_horizon_diagnosis_board
from short_alpha_admission.review.gate import (
    activation_gate_board,
    forward_gate_board,
    forward_gate_evidence_status_board,
    gate_evidence_status_board,
    research_activation_plan,
)
from short_alpha_admission.review.periods import period_board, yearly_board
from short_alpha_admission.paper.evidence import is_qualifying_forward_session
from short_alpha_admission.plugins.configs import policy as preset_policy


def _manifest(path: Path) -> dict[str, Any]:
    file = path / "manifest.json"
    if not file.exists():
        raise FileNotFoundError(f"manifest.json is missing: {path}")
    return json.loads(file.read_text(encoding="utf-8"))


def _periods(manifest: dict[str, Any]) -> PeriodSpec:
    raw = manifest.get("periods", {}) or {}
    return PeriodSpec(**{
        key: tuple(value) for key, value in raw.items()
        if key in {"research", "validation", "lockbox"}
    })


def _read_run(path: Path) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict[str, Any]]:
    source = RunSource.open(path, verify_hashes=True)
    manifest = source.manifest
    daily_path = path / "all_strategy_daily_pnl.parquet"
    execution_path = path / "all_execution_board.parquet"
    holdings_path = path / "portfolio_holdings.parquet"
    if not daily_path.exists():
        raise FileNotFoundError(f"all_strategy_daily_pnl.parquet is missing: {path}")
    daily = pd.read_parquet(daily_path)
    executions = pd.read_parquet(execution_path) if execution_path.exists() else pd.DataFrame()
    holdings = pd.read_parquet(holdings_path) if holdings_path.exists() else pd.DataFrame()
    daily["trade_date"] = pd.to_datetime(daily["trade_date"])
    if "scenario_id" not in daily:
        raise ValueError(f"scenario_id is required in canonical daily PnL: {daily_path}")
    if not executions.empty:
        if "scenario_id" not in executions:
            raise ValueError(f"scenario_id is required in canonical execution board: {execution_path}")
        for column in ("signal_date", "entry_date", "trade_date"):
            if column in executions:
                executions[column] = pd.to_datetime(executions[column])
    if not holdings.empty and "trade_date" in holdings:
        holdings["trade_date"] = pd.to_datetime(holdings["trade_date"])
    daily["source_run_id"] = str(manifest.get("run_id", path.name))
    manifest["source_quality"] = manifest.get("source_quality", "current_run")
    if not manifest.get("primary_scenario"):
        raise ValueError(f"primary_scenario is required in canonical manifest: {path}")
    if not executions.empty:
        executions["source_run_id"] = str(manifest.get("run_id", path.name))
    if not holdings.empty:
        holdings["source_run_id"] = str(manifest.get("run_id", path.name))
    return daily, executions, holdings, manifest


def _deduplicate(frame: pd.DataFrame, keys: list[str], value_columns: list[str]) -> tuple[pd.DataFrame, pd.DataFrame]:
    if frame.empty:
        return frame, pd.DataFrame()
    frame = frame.sort_values("source_run_id").copy()
    conflicts = []
    duplicate_rows = frame[frame.duplicated(keys, keep=False)]
    for key, group in duplicate_rows.groupby(keys, dropna=False, sort=False):
        for column in value_columns:
            if column not in group:
                continue
            values = pd.to_numeric(group[column], errors="coerce").dropna().round(12).unique()
            if len(values) > 1:
                row = dict(zip(keys, key if isinstance(key, tuple) else (key,)))
                row.update({"field": column, "values": ",".join(map(str, values)), "source_runs": ",".join(group.source_run_id.astype(str).unique())})
                conflicts.append(row)
    return frame.drop_duplicates(keys, keep="last"), pd.DataFrame(conflicts)


def _complete_forward_session_days(book_dir: Path) -> int:
    """Count same-day complete forward sessions, including zero-PnL days."""
    sessions_dir = book_dir / "sessions"
    return sum(
        is_qualifying_forward_session(session)
        for session in sessions_dir.glob("trade_date=*") if sessions_dir.exists()
    )


def _forward_session_days_by_strategy(book_dir: Path) -> dict[str, int]:
    """Count qualifying forward observations independently per strategy."""
    counts: dict[str, int] = {}
    sessions_dir = book_dir / "sessions"
    if not sessions_dir.exists():
        return counts
    for session in sessions_dir.glob("trade_date=*"):
        if not is_qualifying_forward_session(session):
            continue
        plan_path = session / "activation_candidate_plan.csv"
        if not plan_path.is_file():
            continue
        plan = pd.read_csv(plan_path)
        if "strategy_id" not in plan:
            continue
        for strategy_id in plan["strategy_id"].dropna().astype(str).unique():
            counts[strategy_id] = counts.get(str(strategy_id), 0) + 1
    return counts


def build_longitudinal_review(run_dirs: list[Path], output_dir: Path, paper_dir: Path | None = None,
                              activation_policy_path: Path | None = None,
                              overwrite: bool = False) -> Path:
    if not run_dirs:
        raise ValueError("at least one run directory is required")
    runs = [path.expanduser().resolve() for path in run_dirs]
    output_dir = output_dir.expanduser().resolve()
    if output_dir.exists() and any(output_dir.iterdir()) and not overwrite:
        raise FileExistsError(f"longitudinal review exists; use overwrite=True or a new versioned output directory: {output_dir}")
    if output_dir.exists() and overwrite:
        for child in output_dir.iterdir():
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
    daily_parts, execution_parts, holding_parts, manifests = [], [], [], []
    for path in runs:
        daily, executions, holdings, manifest = _read_run(path)
        daily_parts.append(daily)
        if not executions.empty:
            execution_parts.append(executions)
        if not holdings.empty:
            holding_parts.append(holdings)
        manifests.append(manifest)
    canonical_contract = {
        "primary_scenario": manifests[0].get("primary_scenario"),
        "periods": manifests[0].get("periods"),
        "benchmark_id": manifests[0].get("benchmark_id"),
    }
    for path, manifest in zip(runs[1:], manifests[1:]):
        candidate = {key: manifest.get(key) for key in canonical_contract}
        if candidate != canonical_contract:
            raise ValueError(f"longitudinal source contract mismatch: {path}")
    daily = pd.concat(daily_parts, ignore_index=True)
    executions = pd.concat(execution_parts, ignore_index=True) if execution_parts else pd.DataFrame()
    holdings = pd.concat(holding_parts, ignore_index=True) if holding_parts else pd.DataFrame()
    daily, daily_conflicts = _deduplicate(
        daily, ["strategy_id", "strategy_version", "scenario_id", "trade_date"],
        ["net_return", "gross_return", "capital_usage", "active_positions"],
    )
    if not executions.empty and {"strategy_id", "signal_date", "stock_code", "scenario_id"}.issubset(executions.columns):
        execution_keys = [
            column for column in (
                "strategy_id", "strategy_version", "signal_date", "stock_code",
                "scenario_id", "signal_instance", "tranche_id",
            ) if column in executions.columns
        ]
        executions, execution_conflicts = _deduplicate(
            executions, execution_keys,
            ["entry_price", "fill_ratio", "can_enter"],
        )
    else:
        execution_conflicts = pd.DataFrame()
    if not holdings.empty and {"strategy_id", "trade_date", "stock_code"}.issubset(holdings.columns):
        holding_keys = [
            column for column in (
                "strategy_id", "strategy_version", "scenario_id", "trade_date",
                "stock_code", "tranche_id",
            ) if column in holdings.columns
        ]
        holdings, holding_conflicts = _deduplicate(
            holdings, holding_keys, ["weight", "market_value", "unrealized_pnl"],
        )
    else:
        holding_conflicts = pd.DataFrame()
    periods = _periods(manifests[0])
    regime_parts = []
    activation_parts = []
    for path in runs:
        file = path / "regime_history.parquet"
        if file.exists():
            regime = pd.read_parquet(file)
            regime["trade_date"] = pd.to_datetime(regime["trade_date"])
            regime_parts.append(regime)
        activation_file = path / "activation_plan_daily.csv"
        if activation_file.exists():
            activation = pd.read_csv(activation_file)
            activation_parts.append(activation)
    regime = pd.concat(regime_parts, ignore_index=True).drop_duplicates("trade_date", keep="last") if regime_parts else pd.DataFrame()
    primary = daily[daily["scenario_id"].eq(manifests[0].get("primary_scenario", daily["scenario_id"].iloc[0]))].copy()
    output_dir.mkdir(parents=True, exist_ok=True)
    daily.to_parquet(output_dir / "longitudinal_daily.parquet", index=False)
    if not executions.empty:
        executions.to_parquet(output_dir / "longitudinal_executions.parquet", index=False)
    if not holdings.empty:
        holdings.to_parquet(output_dir / "longitudinal_holdings.parquet", index=False)
    health = health_check_board(primary, executions=executions, regime_history=regime, periods=periods)
    health.to_csv(output_dir / "review_health_check_board.csv", index=False)
    lhb = lhb_diagnosis_board(executions, primary)
    lhb.to_csv(output_dir / "review_lhb_diagnosis.csv", index=False)
    lhb_horizon = lhb_horizon_diagnosis_board(holdings)
    lhb_horizon.to_csv(output_dir / "review_lhb_horizon_diagnosis.csv", index=False)
    activation = pd.concat(activation_parts, ignore_index=True) if activation_parts else pd.DataFrame()
    policy_frozen_before = None
    if activation.empty and not regime.empty:
        strategy_versions = {
            str(sid): str(group["strategy_version"].dropna().iloc[0])
            for sid, group in primary.groupby("strategy_id")
            if "strategy_version" in group and group["strategy_version"].notna().any()
        }
        if activation_policy_path is None:
            policy_payload = preset_policy("research_four_strategy_v1")
        else:
            policy_path = activation_policy_path.expanduser().resolve()
            try:
                policy_payload = yaml.safe_load(policy_path.read_text(encoding="utf-8")) or {}
            except (OSError, yaml.YAMLError):
                policy_payload = {}
        policy_frozen_before = policy_payload.get("policy_frozen_before")
        activation = research_activation_plan(regime, strategy_versions, policy_payload)
        if not activation.empty:
            activation.to_csv(output_dir / "activation_plan_daily.csv", index=False)
    gate = activation_gate_board(primary, activation, periods=periods)
    gate.to_csv(output_dir / "review_activation_gate_board.csv", index=False)
    forward_paper_days: int | dict[str, int] = 0
    if paper_dir:
        book_config_path = paper_dir / "book_config.json"
        paper_path = paper_dir / "paper_daily_pnl.parquet"
        if book_config_path.exists() and paper_path.exists():
            try:
                book_config = json.loads(book_config_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                book_config = {}
            if str(book_config.get("book_kind", "")).upper() == "FORWARD":
                forward_paper_days = _forward_session_days_by_strategy(paper_dir)
    gate_evidence = gate_evidence_status_board(
        activation,
        periods=periods,
        policy_frozen_before=policy_frozen_before,
        forward_paper_days=forward_paper_days,
    )
    gate_evidence.to_csv(output_dir / "review_gate_evidence_status.csv", index=False)
    strategy_board(primary).to_csv(output_dir / "review_longitudinal_strategy_board.csv", index=False)
    # Rebuild the core period/year boards from the deduplicated longitudinal
    # primary stream. This keeps the HTML useful when several runs are merged,
    # instead of silently showing only the first run's precomputed tables.
    longitudinal_period = period_board(primary, periods)
    longitudinal_yearly = yearly_board(primary)
    single_holdings = holdings if {"strategy_id", "trade_date", "weight"}.issubset(holdings.columns) else None
    single_regime = regime if "status" in regime.columns else None
    longitudinal_single = strategy_board_extended(primary, holdings=single_holdings, regime_history=single_regime)
    longitudinal_period = add_evidence_status(longitudinal_period)
    longitudinal_yearly = add_evidence_status(longitudinal_yearly)
    longitudinal_period.to_csv(output_dir / "review_period_board.csv", index=False)
    longitudinal_yearly.to_csv(output_dir / "review_yearly_board.csv", index=False)
    longitudinal_single.to_csv(output_dir / "review_single_strategy_board.csv", index=False)
    combo_path = runs[0] / "review_combo_marginal.csv"
    single_path = output_dir / "review_single_strategy_board.csv"
    if single_path.exists():
        dispositions = strategy_disposition_board(
            pd.read_csv(single_path), pd.read_csv(combo_path) if combo_path.exists() else pd.DataFrame()
        )
    else:
        dispositions = pd.DataFrame()
    dispositions.to_csv(output_dir / "review_strategy_disposition.csv", index=False)
    coverage = []
    for (sid, ver), group in primary.groupby(["strategy_id", "strategy_version"], dropna=False):
        labels = {str(periods.label(value)) for value in group["trade_date"]}
        coverage.append({"strategy_id": sid, "strategy_version": ver,
                         "date_min": str(group.trade_date.min().date()), "date_max": str(group.trade_date.max().date()),
                         "n_days": len(group), "research": "research" in labels,
                         "validation": "validation" in labels, "lockbox": "lockbox" in labels,
                         "evidence_status": "ok" if {"research", "validation", "lockbox"}.issubset(labels) else "incomplete_history"})
    pd.DataFrame(coverage).to_csv(output_dir / "longitudinal_coverage_board.csv", index=False)
    conflict_parts = [frame for frame in (daily_conflicts, execution_conflicts, holding_conflicts) if not frame.empty]
    conflicts = pd.concat(conflict_parts, ignore_index=True) if conflict_parts else pd.DataFrame()
    conflicts.to_csv(output_dir / "longitudinal_conflicts.csv", index=False)
    source_rows = []
    for path, manifest in zip(runs, manifests):
        source_rows.append({"run_id": manifest.get("run_id", path.name), "path": str(path),
                            "manifest_sha256": sha256_file(path / "manifest.json"),
                            "start": manifest.get("start"), "end": manifest.get("end"),
                            "market_data_snapshot_sha256": manifest.get("market_data", {}).get("snapshot_sha256"),
                            "source_quality": manifest.get("source_quality", "current_run")})
    pd.DataFrame(source_rows).to_csv(output_dir / "longitudinal_sources.csv", index=False)
    paper_summary = None
    paper_comparison = pd.DataFrame()
    forward_gate = pd.DataFrame()
    forward_gate_evidence = forward_gate_evidence_status_board(
        None, policy_frozen_before=None, forward_paper_days=0,
    )
    forward_policy_frozen_before = policy_frozen_before
    if paper_dir:
        paper_path = paper_dir / "paper_daily_pnl.parquet"
        if paper_path.exists():
            paper = pd.read_parquet(paper_path)
            has_paper_dates = "trade_date" in paper.columns
            if has_paper_dates:
                paper["trade_date"] = pd.to_datetime(paper["trade_date"])
            paper_summary = {"path": str(paper_dir.resolve()), "rows": int(len(paper)),
                             "date_min": str(paper["trade_date"].min().date()) if has_paper_dates and not paper.empty else None,
                             "date_max": str(paper["trade_date"].max().date()) if has_paper_dates and not paper.empty else None,
                             "strategy_versions": (paper[["strategy_id", "strategy_version"]]
                                                   .drop_duplicates().to_dict("records")
                                                   if {"strategy_id", "strategy_version"}.issubset(paper.columns) else [])}
            paper.to_parquet(output_dir / "paper_daily_pnl.parquet", index=False)
            book_config_path = paper_dir / "book_config.json"
            if book_config_path.exists():
                try:
                    book_config = json.loads(book_config_path.read_text(encoding="utf-8"))
                    book_kind = str(book_config.get("book_kind", ""))
                except (OSError, json.JSONDecodeError):
                    book_config = {}
                    book_kind = ""
                if book_kind.upper() == "FORWARD":
                    forward_gate = forward_gate_board(paper, paper_dir)
                    forward_policy_path = Path(book_config.get("activation_policy_path", ""))
                    if forward_policy_path.exists():
                        try:
                            forward_policy = yaml.safe_load(forward_policy_path.read_text(encoding="utf-8")) or {}
                            forward_policy_frozen_before = forward_policy.get("policy_frozen_before")
                        except (OSError, yaml.YAMLError):
                            pass
                    forward_gate_evidence = forward_gate_evidence_status_board(
                        paper_dir,
                        policy_frozen_before=forward_policy_frozen_before,
                        forward_paper_days=forward_paper_days,
                    )
            forward_gate.to_csv(output_dir / "review_forward_gate_board.csv", index=False)
            if {"strategy_id", "trade_date", "net_return"}.issubset(paper.columns):
                backtest_columns = ["strategy_id", "trade_date", "net_return"]
                if "strategy_version" in primary.columns:
                    backtest_columns.append("strategy_version")
                backtest = primary[backtest_columns].rename(columns={
                    "net_return": "backtest_net_return",
                    "strategy_version": "backtest_strategy_version",
                })
                paper_keyed = paper.rename(columns={"strategy_version": "paper_strategy_version"})
                comparison = paper_keyed.merge(backtest, on=["strategy_id", "trade_date"], how="inner")
                if "paper_strategy_version" in comparison and "backtest_strategy_version" in comparison:
                    comparison["version_match"] = comparison["paper_strategy_version"].eq(comparison["backtest_strategy_version"])
                else:
                    comparison["version_match"] = False
                if comparison.empty:
                    pd.DataFrame([{"status": "no_overlapping_dates", "paper_date_min": paper["trade_date"].min().date(),
                                    "paper_date_max": paper["trade_date"].max().date(), "backtest_date_max": primary["trade_date"].max().date()}]).to_csv(
                        output_dir / "paper_vs_backtest_comparison.csv", index=False
                    )
                else:
                    comparison["return_difference"] = comparison["net_return"] - comparison["backtest_net_return"]
                    paper_comparison = comparison
                    comparison.to_csv(output_dir / "paper_vs_backtest_comparison.csv", index=False)
    if paper_dir:
        # Always write the artifact so a reused output directory cannot retain
        # a stale forward gate board from an earlier paper book.
        forward_gate.to_csv(output_dir / "review_forward_gate_board.csv", index=False)
    forward_gate_evidence.to_csv(output_dir / "review_forward_gate_evidence_status.csv", index=False)
    payload = {
        "schema_version": "longitudinal_review/1.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_run_ids": [item.get("run_id", path.name) for path, item in zip(runs, manifests)],
        "source_quality": [item.get("source_quality", "current_run") for item in manifests],
        "primary_scenario": manifests[0].get("primary_scenario"),
        "date_min": str(primary.trade_date.min().date()) if not primary.empty else None,
        "date_max": str(primary.trade_date.max().date()) if not primary.empty else None,
        "daily_conflict_count": int(len(daily_conflicts)),
        "execution_conflict_count": int(len(execution_conflicts)),
        "holding_conflict_count": int(len(holding_conflicts)),
        "paper": paper_summary,
        "artifacts": {},
    }
    for file in output_dir.iterdir():
        if file.is_file() and file.name != "manifest.json":
            payload["artifacts"][file.name] = sha256_file(file)
    (output_dir / "manifest.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    _write_html(
        output_dir, payload, pd.DataFrame(coverage), health, lhb, gate,
        paper_comparison, lhb_horizon, gate_evidence, dispositions, forward_gate,
        longitudinal_period, longitudinal_yearly, longitudinal_single, forward_gate_evidence,
    )
    # HTML is generated after the first manifest pass because it needs the
    # report payload. Rewrite only the artifact index afterwards so the fixed
    # manifest records the actual final HTML bytes instead of a stale hash.
    payload["artifacts"] = {
        file.name: sha256_file(file)
        for file in output_dir.iterdir()
        if file.is_file() and file.name != "manifest.json"
    }
    (output_dir / "manifest.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8"
    )
    return output_dir


def _html_table(frame: pd.DataFrame, limit: int = 120) -> str:
    if frame.empty:
        return "<p>暂无数据</p>"
    view = frame.head(limit).copy()
    head = "".join(f"<th>{html.escape(str(col))}</th>" for col in view.columns)
    body = "".join("<tr>" + "".join(f"<td>{html.escape(str(value))}</td>" for value in row) + "</tr>" for row in view.itertuples(index=False, name=None))
    return f'<div class="table"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _write_html(output_dir: Path, payload: dict[str, Any], coverage: pd.DataFrame,
                health: pd.DataFrame, lhb: pd.DataFrame, gate: pd.DataFrame,
                paper_comparison: pd.DataFrame | None = None,
                lhb_horizon: pd.DataFrame | None = None,
                gate_evidence: pd.DataFrame | None = None,
                dispositions: pd.DataFrame | None = None,
                forward_gate: pd.DataFrame | None = None,
                period: pd.DataFrame | None = None,
                yearly: pd.DataFrame | None = None,
                single: pd.DataFrame | None = None,
                forward_gate_evidence: pd.DataFrame | None = None) -> None:
    title = f"长期评估：{payload['source_run_ids'][0]}"
    summary = (
        f"<div class=\"summary\"><b>日期</b> {payload.get('date_min')} 至 {payload.get('date_max')} "
        f"<b>来源</b> {html.escape(', '.join(payload.get('source_run_ids', [])))} "
        f"<b>冲突</b> daily={payload.get('daily_conflict_count')} / execution={payload.get('execution_conflict_count')}</div>"
    )
    sections = [
        ("覆盖与证据状态", coverage),
        ("分段 OOS / Lockbox 表现", period if period is not None else pd.DataFrame()),
        ("分年表现", yearly if yearly is not None else pd.DataFrame()),
        ("单策略总览", single if single is not None else pd.DataFrame()),
        ("策略健康检查", health),
        ("启停策略的样本外审查", gate),
        ("Gate 独立证据状态", gate_evidence if gate_evidence is not None else pd.DataFrame()),
        ("策略研究处置建议", dispositions if dispositions is not None else pd.DataFrame()),
        ("Forward Gate OOS", forward_gate if forward_gate is not None else pd.DataFrame()),
        ("Forward Gate 独立证据状态", forward_gate_evidence if forward_gate_evidence is not None else pd.DataFrame()),
        ("LHB 亏损诊断", lhb),
    ]
    if paper_comparison is not None and not paper_comparison.empty:
        view_columns = [c for c in ["strategy_id", "trade_date", "paper_strategy_version",
                                    "backtest_strategy_version", "version_match",
                                    "net_return", "backtest_net_return", "return_difference"]
                        if c in paper_comparison.columns]
        sections.append(("Paper 与回测版本对齐", paper_comparison[view_columns]))
    if lhb_horizon is not None and not lhb_horizon.empty:
        sections.append(("LHB 持有期诊断", lhb_horizon))
    content = "".join(f"<section><h2>{name}</h2>{_html_table(frame)}</section>" for name, frame in sections)
    document = f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title>
<style>body{{font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:#17242b;background:#f6f8f8;margin:0}}main{{max-width:1440px;margin:auto;padding:24px}}h1{{margin:0 0 8px}}h2{{font-size:18px;margin:28px 0 8px}}.summary{{background:#fff;border:1px solid #d9e2e5;padding:12px;word-spacing:6px}}.table{{overflow:auto;max-height:520px;background:#fff;border:1px solid #d9e2e5}}table{{border-collapse:collapse;width:100%;font-size:12px}}th{{position:sticky;top:0;background:#eef4f5;color:#52656c;text-align:left}}th,td{{padding:7px 9px;border-bottom:1px solid #e8eeee;white-space:nowrap}}tbody tr:hover{{background:#f5fbfb}}.note{{color:#65747b;font-size:12px}}</style><main><h1>{html.escape(title)}</h1><div class="note">只读汇总，不修改任何源 run；小样本状态必须结合 n_days 解读。</div>{summary}{content}</main></html>'''
    (output_dir / "longitudinal_report.html").write_text(document, encoding="utf-8")


def classify_alpha_decay(
    daily: pd.DataFrame,
    *,
    return_col: str = "net_excess",
    watch_days: int = 252,
    retire_days: int = 504,
) -> pd.DataFrame:
    """Classify live/longitudinal alpha decay: ACTIVE / WATCH_DOWNWEIGHT / RETIRE_CANDIDATE."""
    cols = [
        "strategy_id",
        "trailing_12m_return",
        "trailing_24m_return",
        "decay_status",
    ]
    if daily is None or daily.empty or "strategy_id" not in daily.columns:
        return pd.DataFrame(columns=cols)
    frame = daily.copy()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
    col = return_col if return_col in frame.columns else "net_return"
    rows: list[dict[str, object]] = []
    for sid, grp in frame.groupby("strategy_id", dropna=False):
        grp = grp.sort_values("trade_date")
        ser = pd.to_numeric(grp[col], errors="coerce").dropna()
        r12 = float((1.0 + ser.tail(watch_days)).prod() - 1.0) if len(ser) >= watch_days else float("nan")
        r24 = float((1.0 + ser.tail(retire_days)).prod() - 1.0) if len(ser) >= retire_days else float("nan")
        if len(ser) >= retire_days and r24 < 0.0 and r12 < 0.0:
            status = "RETIRE_CANDIDATE"
        elif len(ser) >= watch_days and r12 < 0.0:
            status = "WATCH_DOWNWEIGHT"
        else:
            status = "ACTIVE"
        rows.append(
            {
                "strategy_id": sid,
                "trailing_12m_return": r12,
                "trailing_24m_return": r24,
                "decay_status": status,
            }
        )
    return pd.DataFrame(rows, columns=cols)


def build_monthly_alpha_decay_report(
    daily: pd.DataFrame,
    *,
    paper_deviation_board: pd.DataFrame | None = None,
    return_col: str = "net_excess",
    watch_days: int = 252,
    retire_days: int = 504,
) -> pd.DataFrame:
    """Build a monthly rolling alpha-decay & lifecycle action board per strategy.

    Combines trailing 3m/6m/12m/24m performance with optional ``paper_deviation_board``
    to emit lifecycle actions: ``KEEP``, ``DOWNWEIGHT_50PCT``, or ``RETIRE_REVIEW``.
    """
    cols = [
        "strategy_id",
        "as_of_month",
        "n_days",
        "trailing_3m_return",
        "trailing_6m_return",
        "trailing_12m_return",
        "trailing_24m_return",
        "decay_status",
        "paper_drift_passed",
        "lifecycle_action",
    ]
    if daily is None or daily.empty or "strategy_id" not in daily.columns or "trade_date" not in daily.columns:
        return pd.DataFrame(columns=cols)

    frame = daily.copy()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
    frame = frame.dropna(subset=["trade_date"]).sort_values(["strategy_id", "trade_date"])
    if frame.empty:
        return pd.DataFrame(columns=cols)
    col = return_col if return_col in frame.columns else "net_return"

    drift_map: dict[str, bool] = {}
    if (
        paper_deviation_board is not None
        and not paper_deviation_board.empty
        and {"strategy_id", "paper_drift_passed"}.issubset(paper_deviation_board.columns)
    ):
        for _, drow in paper_deviation_board.iterrows():
            drift_map[str(drow["strategy_id"])] = bool(drow["paper_drift_passed"])

    frame["_ym"] = frame["trade_date"].dt.to_period("M").astype(str)
    rows: list[dict[str, object]] = []
    for sid, grp in frame.groupby("strategy_id", sort=True):
        sid_str = str(sid)
        grp = grp.sort_values("trade_date")
        months = sorted(grp["_ym"].unique())
        paper_ok = drift_map.get(sid_str, True)
        for ym in months:
            sub = grp[grp["_ym"] <= ym]
            ser = pd.to_numeric(sub[col], errors="coerce").dropna()
            n_days = int(len(ser))
            r3 = float((1.0 + ser.tail(63)).prod() - 1.0) if n_days >= 63 else float("nan")
            r6 = float((1.0 + ser.tail(126)).prod() - 1.0) if n_days >= 126 else float("nan")
            r12 = float((1.0 + ser.tail(watch_days)).prod() - 1.0) if n_days >= watch_days else float("nan")
            r24 = float((1.0 + ser.tail(retire_days)).prod() - 1.0) if n_days >= retire_days else float("nan")
            if n_days >= retire_days and r24 < 0.0 and r12 < 0.0:
                status = "RETIRE_CANDIDATE"
                action = "RETIRE_REVIEW"
            elif (n_days >= watch_days and r12 < 0.0) or not paper_ok:
                status = "WATCH_DOWNWEIGHT"
                action = "DOWNWEIGHT_50PCT"
            else:
                status = "ACTIVE"
                action = "KEEP"
            rows.append(
                {
                    "strategy_id": sid_str,
                    "as_of_month": ym,
                    "n_days": n_days,
                    "trailing_3m_return": r3,
                    "trailing_6m_return": r6,
                    "trailing_12m_return": r12,
                    "trailing_24m_return": r24,
                    "decay_status": status,
                    "paper_drift_passed": paper_ok,
                    "lifecycle_action": action,
                }
            )
    return pd.DataFrame(rows, columns=cols)
