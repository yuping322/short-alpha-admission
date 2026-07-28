from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd


def _esc(value: Any) -> str:
    if value is None:
        return ""
    try:
        if bool(pd.isna(value)):
            return ""
    except (TypeError, ValueError):
        pass
    return html.escape(str(value), quote=True)


def _date(value: Any) -> str:
    try:
        parsed = pd.to_datetime(value)
        return "" if pd.isna(parsed) else parsed.date().isoformat()
    except (TypeError, ValueError):
        return _esc(value)


def _pct(value: Any, digits: int = 2) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "--"
    try:
        return f"{float(value) * 100:.{digits}f}%"
    except (TypeError, ValueError):
        return "--"


def _num(value: Any, digits: int = 2) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "--"
    try:
        return f"{float(value):,.{digits}f}"
    except (TypeError, ValueError):
        return _esc(value)


def _status_badge(text: str) -> str:
    cls = text.lower().replace(" ", "-").replace("_", "-")
    return f'<span class="badge badge-{_esc(cls)}">{_esc(text)}</span>'


def _table(headers: list[str], rows: list[list[Any]], classes: str = "") -> str:
    if not rows:
        return '<div class="empty">Empty</div>'
    head = "".join(f"<th>{_esc(item)}</th>" for item in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    return (
        f'<div class="table-scroll">'
        f'<table class="{_esc(classes)}"><thead><tr>{head}</tr></thead>'
        f'<tbody>{body}</tbody></table></div>'
    )


def _build_html(
    title: str,
    run_id: str,
    trade_date: str | None,
    strategies: list[str],
    sections: list[str],
) -> str:
    strat_links = "".join(
        f'<a href="#{_esc(s)}">{_esc(s)}</a>'
        for s in strategies
    )
    return f"""<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)} | Paper Report</title>
<style>
:root {{ --ink: #17242b; --muted: #65747b; --line: #d9e2e5; --paper: #f6f8f8; --panel: #fff; --teal: #176b87; --orange: #b26b24; --red: #a83b3b; --green: #2f7650; --yellow: #8a671c; }}
* {{ box-sizing: border-box; }}
body {{ margin: 0; background: var(--paper); color: var(--ink); font: 14px/1.55 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }}
.topbar {{ background: #162a33; color: #fff; display: flex; align-items: center; justify-content: space-between; padding: 0 28px; height: 52px; }}
.brand {{ font-weight: 800; letter-spacing: .08em; }}
.brand span {{ color: #8bc4d3; }}
.meta {{ color: #cad7da; font-size: 12px; display: flex; gap: 16px; }}
.page {{ max-width: 1400px; margin: auto; padding: 8px 28px 48px; }}
.page-heading {{ display: flex; justify-content: space-between; align-items: end; border-bottom: 1px solid var(--line); padding: 14px 0 18px; margin-bottom: 20px; }}
h1 {{ margin: 4px 0 0; font-size: 26px; }}
h2 {{ margin: 0 0 12px; font-size: 18px; }}
.stamp {{ text-align: right; color: var(--muted); font-size: 11px; }}
.strat-nav {{ display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 18px; }}
.strat-nav a {{ color: var(--teal); text-decoration: none; padding: 5px 10px; border: 1px solid var(--line); border-radius: 4px; font-size: 12px; background: var(--panel); }}
.strat-nav a:hover {{ background: #e2eef1; }}
.section {{ margin-top: 24px; }}
.section-title {{ font-size: 15px; font-weight: 700; margin-bottom: 8px; display: flex; align-items: center; gap: 8px; }}
.section-title .sub {{ font-weight: 400; color: var(--muted); font-size: 12px; }}
.summary-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(180px, 1fr)); gap: 10px; margin-bottom: 18px; }}
.card {{ background: var(--panel); border: 1px solid var(--line); border-radius: 6px; padding: 14px; }}
.card .label {{ font-size: 11px; text-transform: uppercase; color: var(--muted); letter-spacing: .05em; }}
.card .value {{ font-size: 22px; font-weight: 700; margin-top: 4px; }}
.card .value.neg {{ color: var(--red); }}
.card .value.pos {{ color: var(--green); }}
.badge {{ display: inline-block; padding: 2px 6px; border-radius: 3px; font-size: 11px; font-weight: 600; }}
.badge-pass, .badge-ok, .badge-ready {{ background: #dcecdf; color: var(--green); }}
.badge-warn {{ background: #f5e8c9; color: var(--yellow); }}
.badge-block, .badge-data-blocked {{ background: #f3dddd; color: var(--red); }}
.badge-no-signal {{ background: #e8edef; color: var(--muted); }}
.table-scroll {{ overflow-x: auto; max-height: 480px; }}
table {{ border-collapse: collapse; width: 100%; background: var(--panel); font-size: 12px; }}
th {{ text-align: left; color: var(--muted); font-weight: 600; background: #f2f6f6; position: sticky; top: 0; }}
th, td {{ border-bottom: 1px solid #e8eeee; padding: 7px 8px; white-space: nowrap; }}
tbody tr:hover {{ background: #f7fbfb; }}
.empty {{ color: var(--muted); padding: 20px; text-align: center; background: var(--panel); border: 1px solid var(--line); border-radius: 6px; }}
.notice {{ background: #edf6f8; border: 1px solid #bdd8df; border-left: 4px solid var(--teal); border-radius: 6px; padding: 12px 14px; margin: 14px 0 18px; }}
.notice.warn {{ background: #fbf5e8; border-color: #e2c98f; border-left-color: var(--orange); }}
.notice strong {{ display: block; margin-bottom: 3px; }}
.two-col {{ display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }}
.three-col {{ display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 14px; }}
.strat-section {{ scroll-margin-top: 60px; margin-top: 32px; padding-top: 12px; border-top: 2px solid var(--line); }}
.strat-section h2 {{ color: var(--teal); }}
@media (max-width: 900px) {{ .two-col, .three-col {{ grid-template-columns: 1fr; }} .page {{ padding: 8px 14px 32px; }} .topbar {{ padding: 0 14px; }} }}
</style>
</head>
<body>
<div class="topbar"><div class="brand">SHORT ALPHA <span>PAPER</span></div><div class="meta"><span>{_esc(run_id)}</span>{'<span>Date: '+_esc(trade_date)+'</span>' if trade_date else ''}<span>Generated {datetime.now().strftime("%Y-%m-%d %H:%M")}</span></div></div>
<div class="page">
<div class="page-heading"><div><div style="color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.05em;">Paper Report</div><h1>{_esc(title)}</h1></div><div class="stamp">auto-generated</div></div>
<div class="strat-nav">{strat_links}</div>
{"".join(sections)}
</div></body></html>"""


def _health_section(health: pd.DataFrame) -> str:
    if health.empty:
        return ""
    rows = []
    for _, r in health.iterrows():
        rows.append([
            _esc(str(r.get("strategy_id", ""))),
            _esc(str(r.get("dataset_id", ""))),
            _status_badge(str(r.get("status", "UNKNOWN"))),
            _esc(r.get("reason", "")),
            _num(r.get("row_count", 0), 0),
        ])
    blocked = int(health.status.eq("BLOCK").sum()) if "status" in health else 0
    warned = int(health.status.eq("WARN").sum()) if "status" in health else 0
    return f"""<div class="section"><div class="section-title">Data Health<span class="sub">BLOCK={blocked} WARN={warned}</span></div>
{_table(["Strategy","Dataset","Status","Reason","Rows"], rows)}</div>"""


def _status_section(status_df: pd.DataFrame) -> str:
    if status_df.empty:
        return ""
    rows = []
    for _, r in status_df.iterrows():
        st = str(r.get("status", "UNKNOWN"))
        rows.append([
            _esc(str(r.get("strategy_id", ""))),
            _status_badge(str(r.get("run_state", "UNKNOWN"))),
            _status_badge(st),
            _esc(r.get("reason", "")),
        ])
    ready = int(status_df.status.eq("READY").sum()) if "status" in status_df else 0
    blocked = int(status_df.status.eq("DATA_BLOCKED").sum()) if "status" in status_df else 0
    nosig = int(status_df.status.eq("NO_SIGNAL").sum()) if "status" in status_df else 0
    return f"""<div class="section"><div class="section-title">Strategy Status<span class="sub">READY={ready} BLOCKED={blocked} NO_SIGNAL={nosig}</span></div>
{_table(["Strategy","Run State","Status","Reason"], rows)}</div>"""


def _summary_cards(summary: dict[str, Any]) -> str:
    items = [
        ("Trade Date", summary.get("trade_date", "--")),
        ("Strategies", _num(summary.get("strategy_count", 0), 0)),
        ("Signals", _num(summary.get("signal_count", 0), 0)),
        ("Planned T+1", _num(summary.get("planned_order_count", 0), 0)),
        ("Fills", _num(summary.get("fill_count", 0), 0)),
        ("Fill Ratio", _pct(summary.get("fill_ratio", 0))),
    ]
    cards = "".join(
        f'<div class="card"><div class="label">{_esc(label)}</div><div class="value">{value}</div></div>'
        for label, value in items
    )
    return f"""<div class="section"><div class="section-title">Run Summary</div>
<div class="summary-grid">{cards}</div></div>"""


def _pnl_section(pnl: pd.DataFrame, strategy: str | None = None) -> str:
    if pnl.empty:
        return ""
    cols = [c for c in ["strategy_id", "trade_date", "net_return", "gross_return",
                         "capital_usage", "active_positions", "nav",
                         "entry_cost_return", "exit_cost_return", "turnover"]
            if c in pnl.columns]
    if not cols:
        cols = list(pnl.columns[:8])
    rows = []
    for _, r in pnl.iterrows():
        row = []
        for c in cols:
            v = r[c]
            if c in ("net_return", "gross_return", "entry_cost_return", "exit_cost_return"):
                row.append(_pct(v, 4))
            elif c in ("capital_usage", "turnover"):
                row.append(_pct(v))
            elif c in ("active_positions",):
                row.append(_num(v, 0))
            else:
                row.append(_num(v) if isinstance(v, (int, float)) else _esc(str(v)))
        rows.append(row)
    return f"""<div class="section"><div class="section-title">PnL</div>
{_table(cols, rows)}</div>"""


def _holdings_section(holdings: pd.DataFrame, limit: int = 50) -> str:
    if holdings.empty:
        return ""
    cols = [c for c in ["strategy_id", "stock_code", "trade_date", "weight",
                         "entry_date", "exit_date", "exit_status", "day_index",
                         "net_contribution", "gross_contribution"]
            if c in holdings.columns]
    if not cols:
        cols = list(holdings.columns[:8])
    rows = []
    for _, r in holdings.head(limit).iterrows():
        row = []
        for c in cols:
            v = r[c]
            if c == "weight":
                row.append(_pct(v))
            elif c in ("net_contribution", "gross_contribution"):
                row.append(_pct(v, 4))
            elif c == "day_index":
                row.append(_num(v, 0))
            else:
                row.append(_esc(str(v)))
        rows.append(row)
    return f"""<div class="section"><div class="section-title">Holdings (top {limit})</div>
{_table(cols, rows)}</div>"""


def _fills_section(fills: pd.DataFrame, limit: int = 50) -> str:
    if fills.empty:
        return ""
    cols = [c for c in ["strategy_id", "stock_code", "signal_date", "entry_date",
                         "entry_price", "paper_fill_price", "fill_ratio",
                         "can_enter", "reject_reason", "paper_status",
                         "filled_weight", "open_gap"]
            if c in fills.columns]
    if not cols:
        cols = list(fills.columns[:8])
    rows = []
    for _, r in fills.head(limit).iterrows():
        row = []
        for c in cols:
            v = r[c]
            if c == "fill_ratio":
                row.append(_pct(v))
            elif c in ("entry_price", "paper_fill_price"):
                row.append(_num(v, 3))
            elif c in ("filled_weight", "open_gap"):
                row.append(_pct(v, 4) if isinstance(v, (int, float)) else _esc(str(v)))
            elif c in ("can_enter",):
                row.append(_status_badge("SIMULATED" if v else "REJECTED"))
            elif c in ("paper_status",):
                row.append(_status_badge(str(v)))
            elif c == "reject_reason":
                row.append(_esc(str(v)) if v else _status_badge("--"))
            else:
                row.append(_esc(str(v)))
        rows.append(row)
    return f"""<div class="section"><div class="section-title">Fills (top {limit})</div>
{_table(cols, rows)}</div>"""


def _signals_section(signals: pd.DataFrame, limit: int = 30) -> str:
    if signals.empty:
        return ""
    show_cols = ["stock_code", "strategy_id", "signal_date", "score", "rank_pct",
                  "target_weight", "beta_tag", "alpha_tag", "industry_l2"]
    cols = [c for c in show_cols if c in signals.columns]
    if not cols:
        cols = list(signals.columns[:6])
    rows = []
    ordered = signals.sort_values("score", ascending=False) if "score" in signals else signals
    for _, r in ordered.head(limit).iterrows():
        row = []
        for c in cols:
            v = r[c]
            if c in ("score",):
                row.append(_num(v, 3))
            elif c in ("rank_pct", "target_weight"):
                row.append(_pct(v))
            else:
                row.append(_esc(str(v)))
        rows.append(row)
    return f"""<div class="section"><div class="section-title">Top Signals (top {limit})</div>
{_table(cols, rows)}</div>"""


def _planned_orders_section(planned_orders: pd.DataFrame, limit: int = 30) -> str:
    if planned_orders.empty:
        return ""
    show_cols = [
        "stock_code", "strategy_id", "signal_date", "planned_entry_date",
        "paper_status", "run_state", "entry_model", "portfolio_weight",
        "target_weight", "score",
    ]
    cols = [c for c in show_cols if c in planned_orders.columns]
    if not cols:
        cols = list(planned_orders.columns[:8])
    ordered = planned_orders.sort_values("score", ascending=False) if "score" in planned_orders else planned_orders
    rows = []
    for _, r in ordered.head(limit).iterrows():
        row = []
        for c in cols:
            value = r[c]
            if c in ("portfolio_weight", "target_weight"):
                row.append(_pct(value, 4))
            elif c == "score":
                row.append(_num(value, 3))
            elif c == "paper_status":
                row.append(_status_badge(str(value)))
            elif c in ("signal_date", "planned_entry_date"):
                row.append(_date(value))
            else:
                row.append(_esc(str(value)))
        rows.append(row)
    return f"""<div class="section"><div class="section-title">Planned T+1 Entries (top {limit})<span class="sub">{len(planned_orders):,} total</span></div>
{_table(cols, rows)}</div>"""


def _session_notice(
    signals: pd.DataFrame,
    planned_orders: pd.DataFrame,
    fills: pd.DataFrame,
    manifest: dict[str, Any],
) -> str:
    if signals.empty and planned_orders.empty:
        return (
            '<div class="notice warn"><strong>本交易日没有生成信号</strong>'
            '任务已完成，但策略筛选结果为 0；因此计划单、成交、持仓和收益为空是预期结果，不代表流水线失败。</div>'
        )
    if fills.empty and not planned_orders.empty:
        entry_dates = []
        if "planned_entry_date" in planned_orders:
            entry_dates = sorted({_date(value) for value in planned_orders["planned_entry_date"].dropna().unique()})
        entry_text = f'，计划结算日：{", ".join(entry_dates)}' if entry_dates else ""
        first = manifest.get("previous_session") in (None, "", {})
        prefix = "这是该账本的首个 session；" if first else "上一 session 没有可结算成交；"
        return (
            '<div class="notice"><strong>已有计划单，尚未到 T+1 成交日</strong>'
            f'{prefix}本日 {len(planned_orders):,} 笔计划单状态为待结算{_esc(entry_text)}。'
            '当前 fills、持仓和 PnL 为 0 是预期结果。</div>'
        )
    return ""


def _strategy_detail_section(
    sid: str,
    pnl: pd.DataFrame,
    signals: pd.DataFrame,
    planned_orders: pd.DataFrame,
    fills: pd.DataFrame,
    holdings: pd.DataFrame,
    data_health: pd.DataFrame,
) -> str:
    parts = []
    s_pnl = pnl[pnl["strategy_id"].eq(sid)] if "strategy_id" in pnl else pnl
    if not s_pnl.empty:
        total_ret = float(s_pnl["net_return"].sum()) if "net_return" in s_pnl else 0.0
        cls = "pos" if total_ret > 0 else ("neg" if total_ret < 0 else "")
        parts.append(f'<div class="card" style="margin-bottom:12px;"><div class="label">Cumulative Net Return</div><div class="value {cls}">{_pct(total_ret, 4)}</div></div>')
        parts.append(_pnl_section(s_pnl))
    s_signals = signals[signals["strategy_id"].eq(sid)] if "strategy_id" in signals else signals
    if not s_signals.empty:
        parts.append(_signals_section(s_signals))
    s_orders = planned_orders[planned_orders["strategy_id"].eq(sid)] if "strategy_id" in planned_orders else planned_orders
    if not s_orders.empty:
        parts.append(_planned_orders_section(s_orders))
    s_fills = fills[fills["strategy_id"].eq(sid)] if "strategy_id" in fills else fills
    if not s_fills.empty:
        parts.append(_fills_section(s_fills))
    s_holdings = holdings[holdings["strategy_id"].eq(sid)] if "strategy_id" in holdings else holdings
    if not s_holdings.empty:
        parts.append(_holdings_section(s_holdings))
    if not parts:
        parts.append(
            '<div class="empty">本交易日筛选结果为 0：没有信号、计划单、成交、持仓或 PnL。任务本身已完成。</div>'
        )
    return f"""<div id="{_esc(sid)}" class="strat-section">
<h2>{_esc(sid)}</h2>
{" ".join(parts)}</div>"""


def generate_paper_session_report(session_dir: Path, run_id: str = "paper") -> Path:
    """Generate an HTML report for a single paper session directory."""
    health = pd.DataFrame()
    status_df = pd.DataFrame()
    summary_row: dict[str, Any] = {}
    signals = pd.DataFrame()
    planned_orders = pd.DataFrame()
    fills = pd.DataFrame()
    holdings = pd.DataFrame()
    pnl = pd.DataFrame()
    hp = session_dir / "data_health.parquet"
    if hp.exists():
        health = pd.read_parquet(hp)
    sp = session_dir / "strategy_status.csv"
    if sp.exists():
        status_df = pd.read_csv(sp)
    dp = session_dir / "deviation_summary.csv"
    if dp.exists():
        s = pd.read_csv(dp)
        if not s.empty:
            summary_row = s.iloc[0].to_dict()
    sigp = session_dir / "signals.parquet"
    if sigp.exists():
        signals = pd.read_parquet(sigp)
    pop = session_dir / "planned_orders.parquet"
    if pop.exists():
        planned_orders = pd.read_parquet(pop)
    fp = session_dir / "fills.parquet"
    if fp.exists():
        fills = pd.read_parquet(fp)
    hop = session_dir / "holdings.parquet"
    if hop.exists():
        holdings = pd.read_parquet(hop)
    pp = session_dir / "daily_pnl.parquet"
    if pp.exists():
        pnl = pd.read_parquet(pp)
    summary_row["signal_count"] = len(signals)
    summary_row["planned_order_count"] = len(planned_orders)
    summary_row["fill_count"] = len(fills)
    manifest: dict[str, Any] = {}
    mp = session_dir / "manifest.json"
    if mp.exists():
        try:
            candidate = json.loads(mp.read_text(encoding="utf-8"))
            if isinstance(candidate, dict):
                manifest = candidate
        except (OSError, json.JSONDecodeError):
            pass
    trade_date = summary_row.get("trade_date", session_dir.name.replace("trade_date=", ""))
    strategy_ids = sorted(set(
        list(health["strategy_id"].unique() if "strategy_id" in health else []) +
        list(status_df["strategy_id"].unique() if "strategy_id" in status_df else []) +
        list(pnl["strategy_id"].unique() if "strategy_id" in pnl else []) +
        list(signals["strategy_id"].unique() if "strategy_id" in signals else []) +
        list(planned_orders["strategy_id"].unique() if "strategy_id" in planned_orders else [])
    )) or ["unknown"]
    sections = []
    sections.append(_summary_cards(summary_row))
    sections.append(_session_notice(signals, planned_orders, fills, manifest))
    sections.append(_health_section(health))
    sections.append(_status_section(status_df))
    sections.append('<div class="section-title" style="margin-top:28px;">Strategy Details</div>')
    for sid in strategy_ids:
        if sid == "unknown":
            continue
        sections.append(_strategy_detail_section(sid, pnl, signals, planned_orders, fills, holdings, health))
    # Per-strategy PnL summary
    if not pnl.empty and "strategy_id" in pnl.columns:
        strat_pnl = pnl.groupby("strategy_id").agg(net_return=("net_return", "sum")).reset_index()
        strat_pnl = strat_pnl.sort_values("net_return", ascending=False)
        strat_cards = ""
        for _, r in strat_pnl.iterrows():
            cls = "pos" if r["net_return"] > 0 else ("neg" if r["net_return"] < 0 else "")
            net_str = _pct(r["net_return"], 4)
            strat_cards += '<div class="card"><div class="label">' + _esc(r["strategy_id"]) + '</div><div class="value ' + cls + '">' + net_str + '</div></div>'
        if strat_cards:
            sections.append('<div class="section"><div class="section-title">Strategy PnL</div><div class="summary-grid">' + strat_cards + '</div></div>')

    html_content = _build_html(
        title=f"Paper Session - {trade_date}",
        run_id=run_id,
        trade_date=trade_date,
        strategies=strategy_ids,
        sections=sections,
    )
    out = session_dir / "paper_report.html"
    out.write_text(html_content, encoding="utf-8")
    return out


def generate_paper_book_report(book_dir: Path, run_id: str = "paper") -> Path:
    """Generate an HTML report for a consolidated paper book directory."""
    session_dirs = sorted(
        (book_dir / "sessions").glob("trade_date=*")
    ) if (book_dir / "sessions").exists() else []
    rollup_files = {
        "paper_signal_log.parquet": "signals",
        "paper_fill_log.parquet": "fills",
        "paper_holdings.parquet": "holdings",
        "paper_daily_pnl.parquet": "pnl",
        "paper_data_health.parquet": "health",
    }
    data: dict[str, pd.DataFrame] = {}
    for fname, key in rollup_files.items():
        p = book_dir / fname
        if p.exists():
            data[key] = pd.read_parquet(p)
        else:
            data[key] = pd.DataFrame()
    summary: dict[str, Any] = {}
    rp = book_dir / "paper_rollup_summary.csv"
    if rp.exists():
        s = pd.read_csv(rp)
        if not s.empty:
            summary = s.iloc[0].to_dict()
    manifest = {}
    mp = book_dir / "manifest.json"
    if mp.exists():
        manifest = json.loads(mp.read_text(encoding="utf-8"))
    strategy_ids = [s["strategy_id"] for s in manifest.get("strategies", [])]
    sections = []
    sections.append(f"""<div class="summary-grid">
<div class="card"><div class="label">Sessions</div><div class="value">{len(session_dirs)}</div></div>
<div class="card"><div class="label">Last Trade Date</div><div class="value">{_esc(summary.get("last_trade_date", "--"))}</div></div>
<div class="card"><div class="label">Strategies</div><div class="value">{len(strategy_ids)}</div></div>
</div>""")
    if "health" in data and not data["health"].empty:
        sections.append(_health_section(data["health"]))
    if "pnl" in data and not data["pnl"].empty:
        sections.append(_pnl_section(data["pnl"]))
    for sid in strategy_ids:
        sections.append(_strategy_detail_section(
            sid,
            data.get("pnl", pd.DataFrame()),
            data.get("signals", pd.DataFrame()),
            data.get("fills", pd.DataFrame()),
            data.get("holdings", pd.DataFrame()),
            data.get("health", pd.DataFrame()),
        ))
    session_summaries = []
    for sd in session_dirs:
        td = sd.name.replace("trade_date=", "")
        dp = sd / "deviation_summary.csv"
        summ = {}
        if dp.exists():
            s = pd.read_csv(dp)
            if not s.empty:
                summ = s.iloc[0].to_dict()
        session_summaries.append([
            _esc(td),
            _num(summ.get("signal_count", 0), 0),
            _num(summ.get("simulated_order_count", 0), 0),
            _pct(summ.get("fill_ratio", 0)),
        ])
    # -- Fallback: build daily summary from pnl parquet when no session dirs --
    if not session_summaries and "pnl" in data and not data["pnl"].empty:
        pnl_df = data["pnl"]
        if "trade_date" in pnl_df:
            daily = pnl_df.groupby("trade_date").agg(
                total_net_return=("net_return", "sum"),
                total_gross_return=("gross_return", "sum"),
                active_positions=("active_positions", "sum"),
            ).reset_index()
            vol_col = "capital_usage" if "capital_usage" in pnl_df.columns else None
            if vol_col:
                vol = pnl_df.groupby("trade_date")["capital_usage"].mean().reset_index()
                daily = daily.merge(vol, on="trade_date", how="left")
            for _, r in daily.iterrows():
                net_cls = "pos" if r["total_net_return"] > 0 else ("neg" if r["total_net_return"] < 0 else "")
                session_summaries.append([
                    _esc(str(r["trade_date"])),
                    '<span class="value ' + net_cls + '">' + _pct(r["total_net_return"], 4) + '</span>',
                    _num(r.get("active_positions", 0), 0),
                    _pct(r.get("capital_usage", 0)) if vol_col else "--",
                ])

    if session_summaries:
        sections.append(f"""<div class="section"><div class="section-title">Daily Summary</div>
{_table(["Date","Signals","Sim. Orders","Fill Ratio"], session_summaries)}</div>""")
    # Per-strategy PnL summary
    if "pnl" in data and not data["pnl"].empty and "strategy_id" in data["pnl"].columns:
        strat_pnl = data["pnl"].groupby("strategy_id").agg(net_return=("net_return", "sum")).reset_index()
        strat_pnl = strat_pnl.sort_values("net_return", ascending=False)
        strat_cards = ""
        for _, r in strat_pnl.iterrows():
            cls = "pos" if r["net_return"] > 0 else ("neg" if r["net_return"] < 0 else "")
            net_str = _pct(r["net_return"], 4)
            strat_cards += '<div class="card"><div class="label">' + _esc(r["strategy_id"]) + '</div><div class="value ' + cls + '">' + net_str + '</div></div>'
        if strat_cards:
            sections.append('<div class="section"><div class="section-title">Strategy PnL</div><div class="summary-grid">' + strat_cards + '</div></div>')

    html_content = _build_html(
        title=f"Paper Book - {run_id}",
        run_id=run_id,
        trade_date=None,
        strategies=strategy_ids,
        sections=sections,
    )
    out = book_dir / "paper_report.html"
    out.write_text(html_content, encoding="utf-8")
    return out
