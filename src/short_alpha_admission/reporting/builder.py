from __future__ import annotations

import math
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml

from .source import RunSource, records
from ..review.health import health_check_board
from ..review.artifact_names import review_artifact_filename


REPORT_VERSION = "review_packet/1.0"


def _date(value: Any) -> str | None:
    if value is None or pd.isna(value):
        return None
    return pd.Timestamp(value).date().isoformat()


def _float(value: Any, digits: int = 6) -> float | None:
    if value is None or pd.isna(value):
        return None
    value = float(value)
    return round(value, digits) if math.isfinite(value) else None


def _metrics(daily: pd.DataFrame) -> dict[str, Any]:
    if daily.empty or "net_return" not in daily:
        return {"status": "data_missing"}
    frame = daily.copy()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    frame = frame.sort_values("trade_date")
    returns = pd.to_numeric(frame["net_return"], errors="coerce").fillna(0.0)
    nav = pd.to_numeric(frame["nav"], errors="coerce") if "nav" in frame else pd.Series(np.nan, index=frame.index)
    if nav.isna().all():
        nav = (1.0 + returns).cumprod()
    drawdown = nav / nav.cummax() - 1.0
    std = float(returns.std(ddof=0))
    active_positions = pd.to_numeric(frame["active_positions"], errors="coerce").fillna(0) if "active_positions" in frame else pd.Series(0, index=frame.index)
    capital_usage = pd.to_numeric(frame["capital_usage"], errors="coerce").fillna(0) if "capital_usage" in frame else pd.Series(0.0, index=frame.index)
    recovery_days = 0
    longest_recovery = 0
    peak_index = 0
    for index, value in enumerate(drawdown.tolist()):
        if value >= -1e-12:
            longest_recovery = max(longest_recovery, index - peak_index)
            peak_index = index
        else:
            recovery_days = index - peak_index
    longest_recovery = max(longest_recovery, recovery_days)
    max_drawdown = float(drawdown.min())
    ann_return = float(returns.mean() * 252)
    return {
        "status": "ok",
        "start": _date(frame["trade_date"].min()),
        "end": _date(frame["trade_date"].max()),
        "n_days": int(len(frame)),
        "total_return": _float(nav.iloc[-1] - 1.0),
        "ann_return": _float(ann_return),
        "annual_volatility": _float(std * math.sqrt(252)),
        "sharpe": _float(returns.mean() / std * math.sqrt(252)) if std else None,
        "calmar": _float(ann_return / abs(max_drawdown)) if max_drawdown < 0 else None,
        "max_drawdown": _float(max_drawdown),
        "current_drawdown": _float(drawdown.iloc[-1]),
        "worst_day": _float(returns.min()),
        "longest_recovery_days": int(longest_recovery),
        "win_rate": _float((returns > 0).mean()),
        "latest_nav": _float(nav.iloc[-1]),
        "latest_daily_return": _float(returns.iloc[-1]),
        "rolling_20_return": _float(nav.iloc[-1] / nav.iloc[-21] - 1.0) if len(nav) > 20 else None,
        "rolling_60_return": _float(nav.iloc[-1] / nav.iloc[-61] - 1.0) if len(nav) > 60 else None,
        "active_days": int((active_positions > 0).sum()),
        "empty_days": int((active_positions == 0).sum()),
        "avg_capital_usage": _float(capital_usage.mean()),
        "max_capital_usage": _float(capital_usage.max()),
    }


def _series(daily: pd.DataFrame, limit: int = 5000) -> list[dict[str, Any]]:
    if daily.empty:
        return []
    frame = daily.copy().sort_values("trade_date").tail(limit)
    result = []
    for row in frame.to_dict(orient="records"):
        result.append({
            "date": _date(row.get("trade_date")),
            "nav": _float(row.get("nav")),
            "return": _float(row.get("net_return")),
            "benchmark": _float(row.get("benchmark_return")),
            "excess": _float(row.get("net_excess")),
            "active_positions": int(row.get("active_positions", 0) or 0),
            "capital_usage": _float(row.get("capital_usage", 0.0)),
        })
    return result


def _comparison_view(portfolio: dict[str, Any], strategies: list[dict[str, Any]]) -> dict[str, Any]:
    """Create aligned, common-start series for honest cross-strategy comparison."""
    sources = [{
        "id": "portfolio",
        "label": "组合",
        "role": "PORTFOLIO",
        "weight": 1.0,
        "points": portfolio.get("series", []),
    }]
    sources.extend({
        "id": str(item.get("strategy_id")),
        "label": str(item.get("strategy_id")),
        "role": item.get("role", "UNKNOWN"),
        "weight": item.get("portfolio_weight"),
        "points": item.get("series", []),
    } for item in strategies)
    usable = [item for item in sources if item["points"]]
    if not usable:
        return {"status": "data_missing", "series": [], "common_start": None, "common_end": None}
    common_dates = {point.get("date") for point in usable[0]["points"]}
    for item in usable:
        common_dates &= {point.get("date") for point in item["points"]}
    common_dates.discard(None)
    if not common_dates:
        return {"status": "data_missing", "series": [], "common_start": None, "common_end": None}
    ordered_dates = sorted(common_dates)
    output = []
    for item in usable:
        by_date = {point.get("date"): point for point in item["points"]}
        base = by_date[ordered_dates[0]].get("nav")
        if base in (None, 0):
            continue
        navs = []
        for date in ordered_dates:
            raw = by_date[date].get("nav")
            if raw is not None:
                navs.append(float(raw) / float(base))
        if not navs:
            continue
        running_max = navs[0]
        points = []
        for date, nav in zip(ordered_dates, navs):
            running_max = max(running_max, nav)
            points.append({"date": date, "nav": _float(nav), "drawdown": _float(nav / running_max - 1.0)})
        output.append({
            "id": item["id"], "label": item["label"], "role": item["role"],
            "weight": item["weight"], "points": points,
        })
    return {"status": "ok", "common_start": ordered_dates[0], "common_end": ordered_dates[-1], "series": output}


def _risk_return_view(strategies: list[dict[str, Any]], portfolio: dict[str, Any]) -> list[dict[str, Any]]:
    items = [{"strategy_id": "portfolio", "label": "组合", "role": "PORTFOLIO", "portfolio_weight": 1.0, "metrics": portfolio.get("metrics", {})}]
    items.extend({
        "strategy_id": item.get("strategy_id"), "label": item.get("strategy_id"),
        "role": item.get("role", "UNKNOWN"), "portfolio_weight": item.get("portfolio_weight"),
        "metrics": item.get("metrics", {}),
    } for item in strategies)
    return [{
        "strategy_id": item["strategy_id"], "label": item["label"], "role": item["role"],
        "portfolio_weight": item["portfolio_weight"],
        "total_return": item["metrics"].get("total_return"),
        "ann_return": item["metrics"].get("ann_return"),
        "annual_volatility": item["metrics"].get("annual_volatility"),
        "sharpe": item["metrics"].get("sharpe"),
        "max_drawdown": item["metrics"].get("max_drawdown"),
        "rolling_20_return": item["metrics"].get("rolling_20_return"),
        "rolling_60_return": item["metrics"].get("rolling_60_return"),
    } for item in items]


def _execution(executions: pd.DataFrame) -> dict[str, Any]:
    if executions.empty:
        return {"status": "data_missing", "rows": [], "reject_counts": {}}
    frame = executions.copy()
    frame["can_enter"] = frame["can_enter"].fillna(False).astype(bool)
    frame["fill_ratio"] = pd.to_numeric(frame.get("fill_ratio", 0), errors="coerce").fillna(0)
    reasons = frame.loc[~frame["can_enter"], "reject_reason"].fillna("UNKNOWN").astype(str)
    grouped = reasons.value_counts().rename_axis("reason").reset_index(name="count")
    grouped["share"] = grouped["count"] / max(len(frame), 1)
    open_gap = pd.to_numeric(frame["open_gap"], errors="coerce").dropna() if "open_gap" in frame else pd.Series(dtype=float)
    return {
        "status": "ok",
        "signals": int(len(frame)),
        "tradable": int(frame["can_enter"].sum()),
        "rejected": int((~frame["can_enter"]).sum()),
        "tradable_rate": _float(frame["can_enter"].mean()),
        "mean_fill_ratio": _float(frame["fill_ratio"].mean()),
        "mean_open_gap": _float(open_gap.mean()) if not open_gap.empty else None,
        "mean_model_vs_open_bps": _float(pd.to_numeric(frame["model_vs_open_bps"], errors="coerce").mean()) if "model_vs_open_bps" in frame else None,
        "mean_model_vs_vwap_bps": _float(pd.to_numeric(frame["model_vs_vwap_bps"], errors="coerce").mean()) if "model_vs_vwap_bps" in frame else None,
        "capacity_limited": int(((frame["filled_notional"] < frame["requested_notional"]) & frame["can_enter"]).sum()) if {"filled_notional", "requested_notional"}.issubset(frame.columns) else 0,
        "reject_counts": records(grouped),
        "latest_orders": records(frame.sort_values(["signal_date", "stock_code"], ascending=False), 100),
    }


def _latest_signals(signals: pd.DataFrame, executions: pd.DataFrame) -> dict[str, Any]:
    if signals.empty:
        return {"status": "data_missing", "signal_date": None, "rows": []}
    frame = signals.copy()
    frame["signal_date"] = pd.to_datetime(frame["signal_date"])
    latest = frame["signal_date"].max()
    latest = frame[frame["signal_date"].eq(latest)].copy()
    if not executions.empty:
        cols = [c for c in ["stock_code", "signal_date", "can_enter", "reject_reason", "fill_ratio", "entry_price"] if c in executions]
        latest = latest.merge(executions[cols], on=["stock_code", "signal_date"], how="left", suffixes=("", "_execution"))
    display_cols = [
        "stock_code", "signal_date", "rank_pct", "score", "target_weight", "portfolio_weight",
        "beta_tag", "alpha_tag", "capacity_tag", "can_enter", "reject_reason", "fill_ratio", "entry_price",
    ]
    selected = latest[[c for c in display_cols if c in latest]]
    return {"status": "ok", "signal_date": _date(latest["signal_date"].max()), "count": int(len(latest)), "rows": records(selected, 100)}


def _strategy_view(source: RunSource, strategy_id: str, paper: RunSource | None, card: dict[str, Any] | None = None) -> dict[str, Any]:
    daily = source.strategy_parquet(strategy_id, "daily_strategy_pnl.parquet")
    signals = source.strategy_parquet(strategy_id, "signal_board.parquet")
    executions = source.strategy_parquet(strategy_id, "execution_board.parquet")
    holdings = source.strategy_parquet(strategy_id, "holdings.parquet")
    paper_daily = paper.optional_parquet("paper_daily_pnl.parquet") if paper else pd.DataFrame()
    paper_orders = paper.optional_parquet("paper_order_log.parquet") if paper else pd.DataFrame()
    if not paper_daily.empty and "strategy_id" in paper_daily:
        paper_daily = paper_daily[paper_daily["strategy_id"].eq(strategy_id)].copy()
    if not paper_orders.empty and "strategy_id" in paper_orders:
        paper_orders = paper_orders[paper_orders["strategy_id"].eq(strategy_id)].copy()
    latest_holdings = pd.DataFrame()
    if not holdings.empty and "trade_date" in holdings:
        latest_date = pd.to_datetime(holdings["trade_date"]).max()
        latest_holdings = holdings[pd.to_datetime(holdings["trade_date"]).eq(latest_date)].copy()
    spec = next((x for x in source.manifest.get("strategies", []) if x.get("strategy_id") == strategy_id), {})
    decision = source.optional_csv(review_artifact_filename("decision_table"))
    decision_row = decision[decision.get("strategy_id", pd.Series(dtype=str)).eq(strategy_id)] if not decision.empty and "strategy_id" in decision else pd.DataFrame()
    return {
        "strategy_id": strategy_id,
        "version": spec.get("strategy_version"),
        "role": (card or {}).get("admission", {}).get("requested_role", "UNKNOWN"),
        "portfolio_weight": _float(spec.get("portfolio_weight")),
        "known_at_policy": spec.get("known_at_policy", "UNKNOWN"),
        "pit_status": spec.get("pit_status", "unknown"),
        "status": "ok" if not daily.empty else "data_missing",
        "metrics": _metrics(daily),
        "series": _series(daily),
        "paper_metrics": _metrics(paper_daily),
        "paper_series": _series(paper_daily),
        "execution": _execution(executions),
        "paper_execution": _execution(paper_orders),
        "latest_signals": _latest_signals(signals, executions),
        "holding_count": int(holdings["stock_code"].nunique()) if not holdings.empty and "stock_code" in holdings else 0,
        "holding_rows": int(len(holdings)),
        "latest_holdings_date": _date(latest_holdings["trade_date"].max()) if not latest_holdings.empty else None,
        "latest_holdings": records(latest_holdings.sort_values("weight", ascending=False), 100) if not latest_holdings.empty and "weight" in latest_holdings else [],
        "decision": records(decision_row, 1),
        "expected_defects": (card or {}).get("expected_defects", []),
    }


def _overlap_view(source: RunSource, strategy_views: list[dict[str, Any]]) -> dict[str, Any]:
    correlation = source.optional_csv("review_pnl_overlap.csv")
    if correlation.empty:
        correlation = source.optional_csv("pnl_correlation_matrix.csv")
    if correlation.empty:
        correlation = source.optional_csv("review_overlap_risk_board.csv")
    drawdown = source.optional_csv("review_drawdown_overlap.csv")
    holdings = source.optional_csv(review_artifact_filename("holding_overlap_board"))
    marginal = source.optional_csv(review_artifact_filename("combo_marginal_board"))
    if correlation.empty:
        return {"status": "data_blocked", "reason": "review_pnl_overlap.csv is absent", "pnl_correlation": [], "same_crash": [], "holding_overlap": [], "drawdown": [], "marginal": []}
    return {
        "status": "ok" if not holdings.empty and not marginal.empty else "partial",
        "reason": "终审重叠表来自正式 run；相关性仅描述历史样本，不代表未来独立性。",
        "pnl_correlation": records(correlation),
        "same_crash": records(correlation[[c for c in ["left_strategy_id", "right_strategy_id", "same_crash_jaccard", "same_crash_days"] if c in correlation]]),
        "holding_overlap": records(holdings),
        "drawdown": records(drawdown),
        "marginal": records(marginal),
    }


def _quality_view(source: RunSource, strategy_views: list[dict[str, Any]], paper: RunSource | None) -> dict[str, Any]:
    rows = []
    for item in source.manifest.get("strategies", []):
        sid = str(item.get("strategy_id"))
        rows.append({
            "strategy_id": sid,
            "strategy_version": item.get("strategy_version"),
            "signal_count": item.get("signal_count"),
            "tradable_signal_rate": item.get("tradable_signal_rate"),
            "fill_ratio": item.get("fill_ratio"),
            "pit_status": item.get("pit_status", "unknown"),
            "known_at_policy": item.get("known_at_policy", "unknown"),
            "status": "warning" if item.get("pit_status", "").startswith("assumption") else "ok",
        })
    optional = {
        "regime_snapshot.json": (source.path / "regime_snapshot.json").exists(),
        "activation_plan.csv": (source.path / "activation_plan.csv").exists(),
        review_artifact_filename("decision_table"): (source.path / review_artifact_filename("decision_table")).exists(),
        "review_pnl_overlap.csv": (source.path / "review_pnl_overlap.csv").exists(),
        review_artifact_filename("style_attribution_board"): (source.path / review_artifact_filename("style_attribution_board")).exists(),
        "review_drawdown_overlap.csv": (source.path / "review_drawdown_overlap.csv").exists(),
        review_artifact_filename("holding_overlap_board"): (source.path / review_artifact_filename("holding_overlap_board")).exists(),
        review_artifact_filename("combo_marginal_board"): (source.path / review_artifact_filename("combo_marginal_board")).exists(),
        review_artifact_filename("health_check_board"): (source.path / review_artifact_filename("health_check_board")).exists(),
        review_artifact_filename("lhb_diagnosis_board"): (source.path / review_artifact_filename("lhb_diagnosis_board")).exists(),
        review_artifact_filename("activation_gate_board"): (source.path / review_artifact_filename("activation_gate_board")).exists(),
    }
    missing = [name for name, exists in optional.items() if not exists]
    return {
        "status": "warning" if missing or source.warnings else "ok",
        "source_warnings": list(source.warnings),
        "missing_optional_artifacts": missing,
        "strategy_rows": rows,
        "paper_manifest": paper.manifest if paper else None,
    }


def _health_view(source: RunSource) -> list[dict[str, Any]]:
    existing = source.optional_csv(review_artifact_filename("health_check_board"))
    if not existing.empty:
        return records(existing)
    daily = source.optional_parquet("all_strategy_daily_pnl.parquet")
    executions = source.optional_parquet("all_execution_board.parquet")
    regime = source.optional_parquet("regime_history.parquet")
    if daily.empty:
        return []
    from ..config.runtime import PeriodSpec
    periods = PeriodSpec(**{
        key: tuple(value) for key, value in (source.manifest.get("periods", {}) or {}).items()
        if key in {"research", "validation", "lockbox"}
    })
    return records(health_check_board(daily, executions=executions, regime_history=regime, periods=periods))


def build_views(source: RunSource, paper: RunSource | None = None, cards_dir: Path | None = None) -> dict[str, Any]:
    cards: dict[str, dict[str, Any]] = {}
    for item in source.manifest.get("strategies", []):
        card_path = cards_dir / Path(str(item.get("card", ""))).name if cards_dir and item.get("card") else None
        if card_path and card_path.exists():
            cards[str(item["strategy_id"])] = yaml.safe_load(card_path.read_text(encoding="utf-8")) or {}
    strategies = [_strategy_view(source, sid, paper, cards.get(sid)) for sid in source.strategy_ids]
    portfolio_daily = source.optional_parquet("portfolio_daily_pnl.parquet")
    portfolio = {"metrics": _metrics(portfolio_daily), "series": _series(portfolio_daily)}
    regime = source.optional_json("regime_snapshot.json", {}) or {}
    activation = source.optional_csv("activation_plan.csv")
    return {
        "report_version": REPORT_VERSION,
        "generated_at": datetime.now().astimezone().isoformat(),
        "source": {
            "run_id": source.run_id,
            "run_path": str(source.path),
            "manifest_sha256": source.manifest_sha256,
            "mode": "BACKTEST",
            "start": source.manifest.get("start"),
            "end": source.manifest.get("end"),
        },
        "paper_source": {
            "run_id": paper.run_id,
            "manifest_sha256": paper.manifest_sha256,
            "mode": "HISTORICAL_REPLAY",
        } if paper else None,
        "portfolio": portfolio,
        "comparison": _comparison_view(portfolio, strategies),
        "risk_return": _risk_return_view(strategies, portfolio),
        "regime": regime if regime else {"status": "DataBlocked", "reason": "regime_snapshot.json is absent"},
        "activation": records(activation),
        "strategies": strategies,
        "overlap": _overlap_view(source, strategies),
        "data_quality": _quality_view(source, strategies, paper),
        "health_checks": _health_view(source),
    }


def build_review_packet(source_dir: Path, output_dir: Path, paper_dir: Path | None = None, verify_hashes: bool = True) -> Path:
    source = RunSource.open(source_dir, verify_hashes=verify_hashes)
    paper = RunSource.open(paper_dir, verify_hashes=verify_hashes) if paper_dir else None
    views = build_views(source, paper)
    from .renderer import render_packet
    return render_packet(views, output_dir)
