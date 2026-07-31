#!/usr/bin/env python3
"""Build a stable, source-backed daily landing page for the formal paper book.

The formal computation runtime remains frozen. This controller-side renderer
only reads immutable book/session artifacts and writes a self-contained HTML
page plus a compact JSON payload for operators.
"""
from __future__ import annotations

import argparse
import html
import json
import math
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))

from short_alpha_admission.config import load_config


def _clean(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (pd.Timestamp,)):
        if pd.isna(value):
            return None
        return value.isoformat()
    if value is pd.NaT:
        return None
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, float) and (math.isnan(value) or not math.isfinite(value)):
        return None
    if isinstance(value, (np.integer, np.floating)):
        return value.item()
    return value


def _safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe(v) for v in value]
    return _clean(value)


def _text(value: Any, default: str = "") -> str:
    value = _clean(value)
    return default if value is None else str(value)


def _num(value: Any, digits: int = 0) -> str:
    value = _clean(value)
    if value is None:
        return "—"
    try:
        return f"{float(value):,.{digits}f}"
    except (TypeError, ValueError):
        return _text(value)


def _pct(value: Any, digits: int = 2) -> str:
    value = _clean(value)
    if value is None:
        return "—"
    try:
        return f"{float(value) * 100:.{digits}f}%"
    except (TypeError, ValueError):
        return "—"


def _read(path: Path, kind: str = "parquet") -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    try:
        return pd.read_parquet(path) if kind == "parquet" else pd.read_csv(path)
    except Exception:
        return pd.DataFrame()


def _json_file(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _history(frame: pd.DataFrame) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if frame.empty or "trade_date" not in frame.columns or "net_return" not in frame.columns:
        return [], {"observation_days": 0, "latest_nav": None, "cumulative_return": None, "max_drawdown": None}
    work = frame.copy()
    work["trade_date"] = pd.to_datetime(work["trade_date"], errors="coerce")
    work["net_return"] = pd.to_numeric(work["net_return"], errors="coerce")
    work = work.dropna(subset=["trade_date", "net_return"]).sort_values("trade_date")
    if work.empty:
        return [], {"observation_days": 0, "latest_nav": None, "cumulative_return": None, "max_drawdown": None}
    nav = pd.to_numeric(work.get("nav", pd.Series(np.nan, index=work.index)), errors="coerce")
    if nav.isna().all():
        nav = (1.0 + work["net_return"]).cumprod()
    else:
        nav = nav.fillna((1.0 + work["net_return"]).cumprod())
    drawdown = nav / nav.cummax() - 1.0
    points = [{
        "date": timestamp.date().isoformat(),
        "net_return": float(ret),
        "nav": float(n),
        "drawdown": float(dd),
    } for timestamp, ret, n, dd in zip(work["trade_date"], work["net_return"], nav, drawdown)]
    return points, {
        "observation_days": int(len(points)),
        "latest_nav": float(nav.iloc[-1]),
        "cumulative_return": float(nav.iloc[-1] - 1.0),
        "max_drawdown": float(drawdown.min()),
        "latest_return": float(work["net_return"].iloc[-1]),
    }


def _svg_line(points: list[dict[str, Any]], key: str, title: str, *, percent: bool = False) -> str:
    values = [p.get(key) for p in points if p.get(key) is not None]
    if not values:
        return f'<div class="empty">{html.escape(title)}：暂无有效观测</div>'
    width, height, pad = 780, 250, 42
    low, high = min(values), max(values)
    if high == low:
        high, low = high + 1e-9, low - 1e-9
    coords = []
    for index, point in enumerate(points):
        value = point.get(key)
        if value is None:
            continue
        x = pad + (width - 2 * pad) * index / max(len(points) - 1, 1)
        y = height - pad - (height - 2 * pad) * (float(value) - low) / (high - low)
        coords.append(f"{x:.1f},{y:.1f}")
    fmt = _pct if percent else lambda v, d=3: _num(v, d)
    path = " ".join(coords)
    return f'''<div class="chart"><div class="chart-title">{html.escape(title)}<span>{html.escape(points[0]["date"])} → {html.escape(points[-1]["date"])}</span></div>
<svg viewBox="0 0 {width} {height}" role="img" aria-label="{html.escape(title)}"><line class="axis" x1="{pad}" y1="{height-pad}" x2="{width-pad}" y2="{height-pad}"/><line class="grid" x1="{pad}" y1="{pad}" x2="{width-pad}" y2="{pad}"/><polyline class="line" points="{path}"/><text class="axis-label" x="{pad}" y="18">{html.escape(fmt(high))}</text><text class="axis-label" x="{pad}" y="{height-5}">{html.escape(fmt(low))}</text><text class="axis-label" x="{width-pad}" y="{height-5}" text-anchor="end">{html.escape(points[-1]["date"])}</text></svg></div>'''


def _svg_bars(rows: list[dict[str, Any]], key: str, title: str, *, percent: bool = False) -> str:
    usable = [(str(row.get("label", "")), _clean(row.get(key))) for row in rows]
    usable = [(label, float(value)) for label, value in usable if value is not None]
    if not usable:
        return f'<div class="empty">{html.escape(title)}：暂无有效数据</div>'
    usable = usable[:12]
    width, left, right, row_height = 820, 180, 42, 30
    height = 56 + row_height * len(usable)
    low, high = min(0.0, min(v for _, v in usable)), max(0.0, max(v for _, v in usable))
    span = high - low or 1.0
    zero = left + (width - left - right) * (-low) / span
    bars = []
    for i, (label, value) in enumerate(usable):
        y = 28 + i * row_height
        x1 = left + (width - left - right) * (min(value, 0) - low) / span
        x2 = left + (width - left - right) * (max(value, 0) - low) / span
        color = "#28784d" if value >= 0 else "#b13d3d"
        shown = _pct(value, 2) if percent else _num(value, 4)
        anchor = "start" if value >= 0 else "end"
        text_x = x2 + 7 if value >= 0 else x1 - 7
        bars.append(f'<text class="bar-label" x="{left-10}" y="{y+15}" text-anchor="end">{html.escape(label)}</text><rect x="{x1:.1f}" y="{y}" width="{max(x2-x1, 1):.1f}" height="18" rx="3" fill="{color}"/><text class="bar-value" x="{text_x:.1f}" y="{y+14}" text-anchor="{anchor}">{html.escape(shown)}</text>')
    return f'''<div class="chart"><div class="chart-title">{html.escape(title)}</div><svg viewBox="0 0 {width} {height}" role="img" aria-label="{html.escape(title)}"><line class="zero" x1="{zero:.1f}" y1="16" x2="{zero:.1f}" y2="{height-12}"/>{''.join(bars)}</svg></div>'''


def _table(headers: list[str], rows: list[list[Any]]) -> str:
    head = "".join(f"<th>{html.escape(str(x))}</th>" for x in headers)
    body = "".join("<tr>" + "".join(f"<td>{x}</td>" for x in row) + "</tr>" for row in rows)
    return f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _badge(value: Any) -> str:
    text = _text(value, "—")
    cls = "".join(ch if ch.isalnum() else "-" for ch in text).strip("-")
    return f'<span class="badge {html.escape(cls)}">{html.escape(text)}</span>'


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def _document(payload: dict[str, Any]) -> str:
    summary = payload["summary"]
    portfolio = summary["portfolio"]
    cards = [
        ("组合净值", _num(portfolio.get("latest_nav"), 4)),
        ("累计收益", _pct(portfolio.get("cumulative_return"), 3)),
        ("最大回撤", _pct(portfolio.get("max_drawdown"), 3)),
        ("当日收益", _pct(portfolio.get("latest_return"), 3)),
        ("信号 / 计划单", f'{summary["signals"]:,} / {summary["planned_orders"]:,}'),
        ("成交 / 拒单", f'{summary["fills"]:,} / {summary["rejected"]:,}'),
        ("持仓 / 资金使用", f'{summary["holding_count"]:,} / {_pct(summary.get("capital_usage"), 1)}'),
        ("数据告警", f'{summary["data_warn_count"]:,} / {summary["hard_error_count"]:,}'),
    ]
    cards_html = "".join(f'<article class="kpi"><span>{html.escape(label)}</span><b>{html.escape(value)}</b></article>' for label, value in cards)
    strategy_rows = []
    for row in payload["strategies"]:
        strategy_rows.append([
            f'<b>{html.escape(row["strategy_id"])}</b>', _badge(row.get("run_state")), _badge(row.get("status")),
            html.escape(_pct(row.get("portfolio_contribution"), 3)), html.escape(_pct(row.get("net_return"), 3)),
            html.escape(_num(row.get("active_positions"), 0)), html.escape(_pct(row.get("capital_usage"), 1)),
            html.escape(_pct(row.get("fill_ratio"), 1)),
        ])
    holding_rows = [[html.escape(_text(row.get("stock_code"))), html.escape(_pct(row.get("weight"), 3)), html.escape(_num(row.get("filled_notional"), 0)), html.escape(_text(row.get("exit_status"), "OPEN")), html.escape(_num(row.get("day_index"), 0))] for row in payload["holdings"]]
    health_rows = [[html.escape(_text(row.get("dataset_id"))), _badge(row.get("status")), html.escape(_text(row.get("reason"))), html.escape(_num(row.get("row_count"), 0))] for row in payload["health"]]
    reject_rows = [{"label": label, "count": count} for label, count in payload["reject_counts"].items()]
    attribution_rows = [[html.escape(_text(row.get("strategy_id"))), html.escape(_pct(row.get("model_return"), 3)), html.escape(_pct(row.get("paper_return"), 3)), html.escape(_pct(row.get("total_gap"), 3)), html.escape(_pct(row.get("slippage_contribution"), 3)), html.escape(_pct(row.get("fill_ratio_contribution"), 3)), html.escape(_pct(row.get("rejection_contribution"), 3))] for row in payload["attribution"]]
    session_link = payload.get("session_report_link", "")
    book_link = payload.get("book_report_link", "")
    links = " ".join(f'<a href="{html.escape(link)}">{html.escape(label)}</a>' for label, link in [("本日 session 报告", session_link), ("账本完整报告", book_link)] if link)
    regime = payload.get("regime", {})
    activation_rows = [[html.escape(_text(row.get("strategy_id"))), _badge(row.get("enabled")), html.escape(_num(row.get("weight_multiplier"), 2)), html.escape(_text(row.get("recommended_action"), "—")), html.escape(_text(row.get("gate_mode"), "—"))] for row in payload["activation"]]
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>正式盘每日展示 · {html.escape(payload["trade_date"])}</title>
<style>:root{{--ink:#14252c;--muted:#65767d;--paper:#f3f6f7;--panel:#fff;--line:#d7e0e3;--teal:#176b87;--green:#28784d;--red:#b13d3d;--amber:#a76b17;--navy:#162a33}}*{{box-sizing:border-box}}body{{margin:0;background:var(--paper);color:var(--ink);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}}a{{color:var(--teal)}}header{{background:var(--navy);color:#fff;padding:20px 28px}}header div{{max-width:1800px;margin:auto}}h1{{margin:3px 0;font-size:28px}}header p{{color:#c5d3d6;margin:0}}main{{max-width:1800px;margin:auto;padding:18px 28px 58px}}.meta{{color:var(--muted);font-size:12px;margin:8px 0 14px}}.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}}.kpi,.panel{{background:var(--panel);border:1px solid var(--line);border-radius:9px}}.kpi{{padding:12px}}.kpi span{{display:block;color:var(--muted);font-size:11px}}.kpi b{{display:block;font-size:22px;margin-top:4px}}.panel{{margin-top:14px;padding:16px}}.panel h2{{margin:0 0 3px;font-size:18px}}.sub{{color:var(--muted);font-size:12px}}.grid2{{display:grid;grid-template-columns:minmax(0,1.2fr) minmax(0,.8fr);gap:14px}}.chart{{overflow:auto;margin-top:10px}}.chart-title{{display:flex;justify-content:space-between;color:var(--muted);font-size:12px;margin-bottom:5px}}.chart-title span{{font-size:11px}}svg{{display:block;width:100%;min-width:620px;background:#fbfcfc}}.axis,.grid,.zero{{stroke:#dfe7e9;stroke-width:1}}.grid{{stroke:#edf1f2}}.zero{{stroke:#9aa8ad;stroke-dasharray:4 4}}.line{{fill:none;stroke:var(--teal);stroke-width:3;stroke-linecap:round;stroke-linejoin:round}}.axis-label,.bar-label,.bar-value{{fill:#53656d;font-size:11px}}.bar-value{{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}}.table-wrap{{overflow:auto;max-height:560px}}table{{border-collapse:collapse;width:100%;font-size:12px}}th{{position:sticky;top:0;background:#eef3f4;color:#53666d;text-align:left}}td,th{{padding:8px 9px;border-bottom:1px solid #e7edef;white-space:nowrap}}tbody tr:hover{{background:#f3f9fa}}.badge{{display:inline-block;padding:2px 7px;border-radius:10px;font-size:10px;font-weight:700;background:#e5eef2;color:var(--teal)}}.ACTIVE,.COMPLETE,.PASS,.READY{{background:#dcecdf;color:var(--green)}}.STRESS,.WARN,.PARTIAL{{background:#f5e8c9;color:var(--amber)}}.FAILED,.BLOCKED,.REJECTED{{background:#f3dddd;color:var(--red)}}.empty{{padding:34px;text-align:center;color:var(--muted);background:#f7f9f9}}footer{{color:var(--muted);font-size:11px;border-top:1px solid var(--line);padding-top:12px;margin-top:22px}}@media(max-width:900px){{main{{padding:12px}}header{{padding:16px}}.grid2{{grid-template-columns:1fr}}}}</style></head><body>
<header><div><div style="color:#9dc9d4;font-size:11px;font-weight:800;letter-spacing:.12em">SHORT ALPHA · FORMAL PAPER</div><h1>正式盘每日展示</h1><p>交易日 {html.escape(payload["trade_date"])} · {_badge(payload["session_status"])} · {_badge(regime.get("status", "UNKNOWN"))}</p></div></header><main>
<div class="meta">证据：{html.escape(_text(payload.get("evidence_class"), "forward_paper"))} · 计算版本：{html.escape(_text(payload.get("computation_contract_hash"))[:12])} · 数据版本：{html.escape(_text(payload.get("data_release_id"))[:12])} · {links}</div>
<section class="kpis">{cards_html}</section>
<section class="panel"><h2>组合趋势</h2><div class="sub">正式组合口径；净值从已有历史观测计算，回撤基于组合净值序列。</div><div class="grid2">{_svg_line(payload["portfolio_series"], "nav", "组合净值")}{_svg_line(payload["portfolio_series"], "drawdown", "组合回撤", percent=True)}</div></section>
<section class="grid2"><section class="panel"><h2>策略组合贡献</h2><div class="sub">只展示 portfolio contribution，不把 standalone 收益相加。</div>{_svg_bars([{"label": row["strategy_id"], "value": row.get("portfolio_contribution")} for row in payload["strategies"]], "value", "当日组合贡献", percent=True)}</section><section class="panel"><h2>执行质量</h2><div class="sub">成交覆盖与拒绝原因分开，避免滑点导致成交率超过预算覆盖。</div>{_svg_bars(reject_rows, "count", "拒绝原因", percent=False)}<p class="sub">计划单 {summary["planned_orders"]:,} · fills {summary["fills"]:,} · 拒绝 {summary["rejected"]:,} · 预算成交率 {_pct(summary.get("fill_ratio"), 1)}</p></section></section>
<section class="panel"><h2>正式策略状态</h2><div class="sub">权重、信号、收益和资金使用均按当日 session 产物。</div>{_table(["策略","运行","结果","组合贡献","独立收益","持仓","资金使用","预算成交率"], strategy_rows)}</section>
<section class="grid2"><section class="panel"><h2>市场状态与激活计划</h2><div class="sub">状态：{_badge(regime.get("status"))} · 阶段：{html.escape(_text(regime.get("market_phase_label"), _text(regime.get("market_phase"), "—")))} · 健康：{_badge(regime.get("health_status"))}</div><p>5日中位收益 {_pct(regime.get("median_ret_5d"), 2)} · 20日中位收益 {_pct(regime.get("median_ret_20d"), 2)} · 涨停率 {_pct(regime.get("limit_up_rate"), 2)} · 跌停率 {_pct(regime.get("limit_down_rate"), 2)}</p>{_table(["策略","启用","权重乘数","建议动作","Gate"], activation_rows) if activation_rows else '<div class="empty">无激活计划</div>'}</section><section class="panel"><h2>数据健康</h2><div class="sub">硬错误 {summary["hard_error_count"]} · 警告 {summary["data_warn_count"]}</div>{_table(["数据集","状态","原因","行数"], health_rows) if health_rows else '<div class="empty">无数据健康记录</div>'}</section></section>
<section class="panel"><h2>当前持仓</h2><div class="sub">按持仓权重排序，最多显示 100 行。</div>{_table(["股票","权重","已成交金额","退出状态","持仓日"], holding_rows) if holding_rows else '<div class="empty">当前没有持仓</div>'}</section>
<section class="panel"><h2>模型到 Paper 的收益偏差</h2><div class="sub">来源：paper_vs_backtest_attribution.csv；缺失时不补算。</div>{_table(["策略","模型收益","Paper收益","总偏差","滑点","成交率影响","拒绝影响"], attribution_rows) if attribution_rows else '<div class="empty">暂无偏差归因产物</div>'}</section>
<footer>只读展示层 · 正式组合与候选 standalone 严格分离 · 页面数据来源于 immutable session/book artifacts</footer></main></body></html>'''


def build_index(output_root: Path, book_id: str, trade_date: str, *, index_root: Path | None = None, profile: Path | None = None) -> dict[str, Any]:
    output_root = output_root.expanduser().resolve()
    book = output_root / book_id
    session = book / "sessions" / f"trade_date={trade_date}"
    index_root = (index_root or output_root.parent / "formal-index").expanduser().resolve()
    manifest = _json_file(session / "manifest.json") or _json_file(book / "manifest.json")
    status = _read(session / "strategy_status.csv", "csv")
    signals = _read(session / "signals.parquet")
    planned = _read(session / "planned_orders.parquet")
    fills = _read(session / "fills.parquet")
    holdings = _read(session / "holdings.parquet")
    pnl = _read(session / "daily_pnl.parquet")
    health = _read(session / "data_health.parquet")
    activation = _read(session / "activation_candidate_plan.csv", "csv")
    attribution = _read(book / "paper_vs_backtest_attribution.csv", "csv")
    regime = _json_file(session / "regime_snapshot.json")
    portfolio = _read(book / "paper_portfolio_daily_pnl.parquet")
    if portfolio.empty:
        portfolio = _read(book / "paper_daily_pnl.parquet")
        if not portfolio.empty and "portfolio_contribution" in portfolio:
            portfolio = portfolio.groupby("trade_date", as_index=False)["portfolio_contribution"].sum().rename(columns={"portfolio_contribution": "net_return"})
    portfolio_series, portfolio_metrics = _history(portfolio)
    allocations: dict[str, float] = {}
    if profile and profile.exists():
        try:
            allocations = {item.strategy_id: float(getattr(item, "allocation", 0.0)) for item in load_config(profile).allocations}
        except Exception:
            allocations = {}
    strategy_ids = sorted(set(status.get("strategy_id", pd.Series(dtype=str)).astype(str)) | set(pnl.get("strategy_id", pd.Series(dtype=str)).astype(str)))
    latest_pnl = {}
    if not pnl.empty and "strategy_id" in pnl and "trade_date" in pnl:
        pnl["trade_date"] = pd.to_datetime(pnl["trade_date"], errors="coerce")
        for _, row in pnl.sort_values("trade_date").groupby("strategy_id").tail(1).iterrows():
            latest_pnl[str(row["strategy_id"])] = row.to_dict()
    latest_status = {str(row["strategy_id"]): row.to_dict() for _, row in status.iterrows()} if not status.empty and "strategy_id" in status else {}
    execution = fills.get("execution_status", pd.Series(dtype=str)).fillna("UNKNOWN").astype(str)
    reject_counts = Counter(fills.get("reject_reason", pd.Series(dtype=str)).fillna("UNKNOWN").astype(str)) if not fills.empty else Counter()
    reject_counts.pop("", None)
    strategies = []
    for sid in strategy_ids:
        p = latest_pnl.get(sid, {})
        s = latest_status.get(sid, {})
        scoped_fills = fills[fills.get("strategy_id", pd.Series(index=fills.index, dtype=str)).astype(str).eq(sid)] if "strategy_id" in fills else pd.DataFrame()
        requested = pd.to_numeric(scoped_fills.get("requested_notional", pd.Series(dtype=float)), errors="coerce").sum()
        filled_notional = pd.to_numeric(scoped_fills.get("filled_notional", pd.Series(dtype=float)), errors="coerce").sum()
        strategies.append({
            "strategy_id": sid, "run_state": _text(s.get("run_state"), "UNKNOWN"), "status": _text(s.get("status"), "UNKNOWN"),
            "portfolio_contribution": p.get("portfolio_contribution"), "net_return": p.get("net_return"),
            "active_positions": p.get("active_positions"), "capital_usage": p.get("capital_usage"),
            "allocation": allocations.get(sid), "fill_ratio": (float(filled_notional) / float(requested)) if requested else None,
        })
    holdings_rows = holdings.sort_values("weight", ascending=False).head(100).to_dict(orient="records") if not holdings.empty and "weight" in holdings else holdings.to_dict(orient="records")
    health_rows = health.to_dict(orient="records") if not health.empty else []
    activation_rows = activation.to_dict(orient="records") if not activation.empty else []
    attribution_rows = attribution[attribution.get("trade_date", pd.Series(dtype=str)).astype(str).str[:10].eq(trade_date)].to_dict(orient="records") if not attribution.empty and "trade_date" in attribution else attribution.to_dict(orient="records")
    requested_total = pd.to_numeric(fills.get("requested_notional", pd.Series(dtype=float)), errors="coerce").fillna(0).sum()
    summary = {
        "portfolio": portfolio_metrics, "signals": int(len(signals)), "planned_orders": int(len(planned)), "fills": int(len(fills)),
        "rejected": int(execution.eq("REJECTED").sum()), "holding_count": int(len(holdings)),
        "capital_usage": float(pd.to_numeric(pnl.get("capital_usage", pd.Series(dtype=float)), errors="coerce").fillna(0).sum()) if not pnl.empty else 0.0,
        "fill_ratio": float(pd.to_numeric(fills.get("filled_notional", pd.Series(dtype=float)), errors="coerce").fillna(0).sum() / requested_total) if requested_total else None,
        "data_warn_count": int(health.get("status", pd.Series(dtype=str)).astype(str).eq("WARN").sum()) if not health.empty else int(manifest.get("data_health", {}).get("warn_count", 0)),
        "hard_error_count": int(health.get("status", pd.Series(dtype=str)).astype(str).isin(["ERROR", "BLOCKED"]).sum()) if not health.empty else int(manifest.get("data_health", {}).get("block_count", 0)),
    }
    payload: dict[str, Any] = {
        "schema_version": "formal_index/1.0", "trade_date": trade_date, "book_id": book_id,
        "session_status": _text(manifest.get("status"), "UNKNOWN"), "evidence_class": "forward_paper",
        "data_release_id": manifest.get("data_release_id"), "computation_contract_hash": manifest.get("computation_contract_hash"),
        "summary": summary, "portfolio_series": portfolio_series, "strategies": strategies,
        "holdings": holdings_rows, "health": health_rows, "activation": activation_rows, "regime": regime,
        "reject_counts": dict(reject_counts), "attribution": attribution_rows,
    }
    daily = index_root / f"trade_date={trade_date}"
    daily.mkdir(parents=True, exist_ok=True)
    book_report = book / "paper_report.html"
    session_report = session / "paper_report.html"
    payload["book_report_link"] = os.path.relpath(book_report, daily) if book_report.exists() else ""
    payload["session_report_link"] = os.path.relpath(session_report, daily) if session_report.exists() else ""
    _write(daily / "index.json", json.dumps(_safe(payload), ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    _write(daily / "index.html", _document(payload))
    dates = sorted(p.name.removeprefix("trade_date=") for p in index_root.glob("trade_date=*") if p.is_dir())
    latest = dates[-1] if dates else trade_date
    links = "".join(f'<li><a href="trade_date={html.escape(date)}/index.html">{html.escape(date)}</a></li>' for date in reversed(dates))
    _write(index_root / "index.html", f'<!doctype html><meta charset="utf-8"><title>正式盘每日展示</title><h1>正式盘每日展示</h1><p>最新：<a href="trade_date={html.escape(latest)}/index.html">{html.escape(latest)}</a></p><ul>{links}</ul>')
    _write(index_root / "latest.html", f'<!doctype html><meta http-equiv="refresh" content="0; url=trade_date={html.escape(latest)}/index.html"><a href="trade_date={html.escape(latest)}/index.html">打开最新正式盘展示</a>')
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--book-id", required=True)
    parser.add_argument("--trade-date", required=True)
    parser.add_argument("--index-root", type=Path)
    parser.add_argument("--profile", type=Path)
    args = parser.parse_args()
    payload = build_index(args.output_root, args.book_id, args.trade_date, index_root=args.index_root, profile=args.profile)
    print(json.dumps(payload["summary"], ensure_ascii=False, indent=2))
    return 0 if payload["session_status"] in {"COMPLETE", "PARTIAL", "UNKNOWN"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
