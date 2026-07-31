#!/usr/bin/env python3
"""Build the stable cross-book daily landing page.

The page deliberately links formal and candidate dashboards instead of
combining their NAVs or rankings.
"""
from __future__ import annotations

import argparse
import html
import json
import os
from pathlib import Path
from typing import Any


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _pct(value: Any) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value) * 100:.3f}%"
    except (TypeError, ValueError):
        return "—"


def _link(target: Path, source_dir: Path, label: str) -> str:
    if not target.exists():
        return f'<span class="missing">{html.escape(label)}：尚未生成</span>'
    relative = os.path.relpath(target, source_dir)
    return f'<a href="{html.escape(relative)}">{html.escape(label)} →</a>'


def build_index(
    output_root: Path,
    trade_date: str,
    *,
    formal_index: Path | None = None,
    candidate_index: Path | None = None,
) -> Path:
    output_root = output_root.expanduser().resolve()
    formal_index = formal_index.expanduser().resolve() if formal_index else None
    candidate_index = candidate_index.expanduser().resolve() if candidate_index else None
    daily = output_root / f"trade_date={trade_date}"
    daily.mkdir(parents=True, exist_ok=True)
    formal_json = _read_json(formal_index / f"trade_date={trade_date}" / "index.json") if formal_index else {}
    candidate_json = _read_json(candidate_index / f"trade_date={trade_date}" / "index.json") if candidate_index else {}
    formal_summary = formal_json.get("summary", {})
    candidate_summary = candidate_json.get("summary", {})
    formal_portfolio = formal_summary.get("portfolio", {})
    candidate_portfolio = candidate_json.get("candidate_portfolio", {})
    formal_link = _link(formal_index / f"trade_date={trade_date}" / "index.html", daily, "打开正式盘") if formal_index else '<span class="missing">正式盘：未配置</span>'
    candidate_link = _link(candidate_index / f"trade_date={trade_date}" / "index.html", daily, "打开候选盘") if candidate_index else '<span class="missing">候选盘：未配置</span>'
    formal_cards = [
        ("组合净值", f'{formal_portfolio.get("latest_nav", "—")}'),
        ("累计收益", _pct(formal_portfolio.get("cumulative_return"))),
        ("最大回撤", _pct(formal_portfolio.get("max_drawdown"))),
        ("信号 / 成交", f'{formal_summary.get("signals", "—")} / {formal_summary.get("fills", "—")}'),
    ]
    candidate_cards = [
        ("策略", f'{candidate_summary.get("strategy_count", "—")}'),
        ("有收益观测", f'{candidate_summary.get("return_observation_strategies", "—")}'),
        ("ACTIVE 组合累计", _pct(candidate_portfolio.get("cumulative_return"))),
        ("硬错误", f'{candidate_summary.get("error_count", "—")}'),
    ]
    def cards(items: list[tuple[str, str]]) -> str:
        return "".join(f'<div class="metric"><span>{html.escape(label)}</span><b>{html.escape(value)}</b></div>' for label, value in items)
    document = f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Short Alpha 每日展示 · {html.escape(trade_date)}</title>
<style>:root{{--ink:#14252c;--muted:#65767d;--paper:#f3f6f7;--panel:#fff;--line:#d7e0e3;--teal:#176b87;--navy:#162a33;--green:#28784d;--red:#b13d3d}}*{{box-sizing:border-box}}body{{margin:0;background:var(--paper);color:var(--ink);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}}header{{background:var(--navy);color:#fff;padding:24px 28px}}header div,main{{max-width:1400px;margin:auto}}h1{{margin:0 0 4px;font-size:28px}}header p{{margin:0;color:#c5d3d6}}main{{padding:18px 28px 56px}}.book{{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:18px;margin-top:14px}}.book h2{{margin:0 0 3px;font-size:19px}}.book p{{color:var(--muted);font-size:12px;margin:4px 0 14px}}.metrics{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:9px}}.metric{{background:#f5f9f9;border:1px solid #e2e8ea;border-radius:7px;padding:10px}}.metric span{{display:block;color:var(--muted);font-size:11px}}.metric b{{display:block;font-size:20px;margin-top:3px}}a{{color:var(--teal);font-weight:700;text-decoration:none}}.missing{{color:var(--muted)}}.foot{{color:var(--muted);font-size:11px;margin-top:18px}}@media(max-width:700px){{main{{padding:12px}}.metrics{{grid-template-columns:repeat(2,minmax(0,1fr))}}}}</style></head><body>
<header><div><div style="color:#9dc9d4;font-size:11px;font-weight:800;letter-spacing:.12em">SHORT ALPHA · DAILY READOUT</div><h1>每日展示入口</h1><p>交易日 {html.escape(trade_date)} · 正式盘与候选盘保持独立口径</p></div></header><main>
<section class="book"><h2>正式盘</h2><p>正式组合收益、风险、执行、持仓、市场状态和数据健康。</p><div class="metrics">{cards(formal_cards)}</div><p style="margin-top:14px">{formal_link}</p></section>
<section class="book"><h2>候选盘</h2><p>候选策略 standalone 比较、证据漏斗、家族聚合、重复选股和 ACTIVE 候选组合。</p><div class="metrics">{cards(candidate_cards)}</div><p style="margin-top:14px">{candidate_link}</p></section>
<p class="foot">页面只读；正式盘与候选盘不共享 NAV、不混合排名。具体指标请进入对应看板。</p></main></body></html>'''
    (daily / "index.html").write_text(document, encoding="utf-8")
    dates = sorted(p.name.removeprefix("trade_date=") for p in output_root.glob("trade_date=*") if p.is_dir())
    latest = dates[-1] if dates else trade_date
    links = "".join(f'<li><a href="trade_date={html.escape(date)}/index.html">{html.escape(date)}</a></li>' for date in reversed(dates))
    (output_root / "index.html").write_text(f'<!doctype html><meta charset="utf-8"><title>Short Alpha 每日展示</title><h1>Short Alpha 每日展示</h1><p>最新：<a href="trade_date={html.escape(latest)}/index.html">{html.escape(latest)}</a></p><ul>{links}</ul>', encoding="utf-8")
    (output_root / "latest.html").write_text(f'<!doctype html><meta http-equiv="refresh" content="0; url=trade_date={html.escape(latest)}/index.html"><a href="trade_date={html.escape(latest)}/index.html">打开最新每日展示</a>', encoding="utf-8")
    return daily / "index.html"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--trade-date", required=True)
    parser.add_argument("--formal-index", type=Path)
    parser.add_argument("--candidate-index", type=Path)
    args = parser.parse_args()
    print(build_index(args.output_root, args.trade_date, formal_index=args.formal_index, candidate_index=args.candidate_index))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
