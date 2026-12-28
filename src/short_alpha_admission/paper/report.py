from __future__ import annotations

import html
import json
from datetime import datetime
from short_alpha_admission.infrastructure.dates import SHANGHAI_TZ
from pathlib import Path

from short_alpha_admission.infrastructure.files import canonical_json_dumps, atomic_write_text, read_json_dict
from typing import Any

import pandas as pd

from short_alpha_admission.market_data.contracts import contract_for
from short_alpha_admission.paper.evidence import session_evidence_class


def _read_csv_or_empty(path: Path) -> pd.DataFrame:
    """Read an optional report input without failing on a zero-byte CSV."""
    try:
        return pd.read_csv(path)
    except (OSError, ValueError):
        return pd.DataFrame()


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


def _with_fill_ratios(fills: pd.DataFrame) -> pd.DataFrame:
    """Normalize canonical fills to explicit bounded/cash ratios."""
    if fills.empty:
        return fills.copy()
    out = fills.copy()
    requested_notional = pd.to_numeric(
        out.get("requested_notional", pd.Series(0.0, index=out.index)), errors="coerce"
    )
    requested_notional = requested_notional.mask(requested_notional.eq(0))
    filled_notional = pd.to_numeric(
        out.get("filled_notional", pd.Series(0.0, index=out.index)), errors="coerce"
    ).fillna(0.0)
    requested_shares = pd.to_numeric(
        out.get("requested_shares", pd.Series(0.0, index=out.index)), errors="coerce"
    )
    requested_shares = requested_shares.mask(requested_shares.eq(0))
    filled_shares = pd.to_numeric(
        out.get("filled_shares", pd.Series(0.0, index=out.index)), errors="coerce"
    ).fillna(0.0)
    if "model_entry_price" not in out:
        raise ValueError("canonical fills require model_entry_price")
    model_price = pd.to_numeric(out["model_entry_price"], errors="coerce")
    model_filled_notional = (filled_shares * model_price).fillna(0.0)
    model_filled_notional = model_filled_notional.clip(lower=0.0).where(
        requested_notional.isna() | model_filled_notional.le(requested_notional), requested_notional
    )
    out["share_fill_ratio"] = (filled_shares / requested_shares).clip(lower=0.0, upper=1.0)
    out["fill_ratio"] = model_filled_notional / requested_notional
    out["notional_fill_ratio"] = filled_notional / requested_notional
    return out


def _aggregate_fill_ratios(fills: pd.DataFrame) -> tuple[float | None, float | None, float | None]:
    normalized = _with_fill_ratios(fills)
    if normalized.empty:
        return None, None, None
    requested_notional = pd.to_numeric(
        normalized.get("requested_notional", pd.Series(0.0, index=normalized.index)), errors="coerce"
    ).fillna(0.0)
    requested_shares = pd.to_numeric(
        normalized.get("requested_shares", pd.Series(0.0, index=normalized.index)), errors="coerce"
    )
    requested_total = float(requested_notional.sum())
    valid_shares = requested_shares.gt(0)
    requested_share_total = float(requested_shares[valid_shares].sum())
    covered_shares = (
        pd.to_numeric(normalized["share_fill_ratio"], errors="coerce").fillna(0.0)
        * requested_shares.fillna(0.0)
    )
    budget_filled = pd.to_numeric(normalized["fill_ratio"], errors="coerce").fillna(0.0) * requested_notional
    actual_filled = pd.to_numeric(
        normalized.get("filled_notional", pd.Series(0.0, index=normalized.index)), errors="coerce"
    ).fillna(0.0)
    return (
        float(budget_filled.sum() / requested_total) if requested_total else None,
        float(covered_shares[valid_shares].sum() / requested_share_total) if requested_share_total else None,
        float(actual_filled.sum() / requested_total) if requested_total else None,
    )


def _unit_contract_rows(manifest: dict[str, Any]) -> list[list[str]]:
    """Show effective units for warned reads without altering frozen evidence."""
    rows: list[list[str]] = []
    reads = (manifest.get("data_snapshot") or {}).get("reads") or []
    for read in reads:
        issues = read.get("issues") or []
        status = str(read.get("status", "UNKNOWN"))
        recorded = str(read.get("unit_contract") or "")
        dataset_id = str(read.get("dataset_id") or "unknown")
        try:
            effective = contract_for(dataset_id).unit_contract
        except KeyError:
            effective = recorded
        corrected = bool(recorded and effective != recorded)
        if status.upper() != "WARN" and not issues and not corrected:
            continue
        record_note = recorded if corrected else "--"
        rows.append([
            _esc(dataset_id),
            _status_badge(status),
            f'<span class="wrap-text">{_esc(effective)}</span>',
            f'<span class="wrap-text">{_esc(record_note)}</span>',
        ])
    return rows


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
        f'<table class="filterable {_esc(classes)}"><thead><tr>{head}</tr></thead>'
        f'<tbody>{body}</tbody></table></div>'
    )


def _build_html(
    title: str,
    run_id: str,
    trade_date: str | None,
    strategies: list[str],
    sections: list[str],
    back_link: str | None = None,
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
.report-tools {{ position: sticky; top: 0; z-index: 8; display: flex; gap: 10px; align-items: center; background: rgba(246,248,248,.96); backdrop-filter: blur(8px); padding: 10px 0; }}
.report-tools input {{ flex: 1; max-width: 520px; border: 1px solid var(--line); border-radius: 6px; padding: 9px 11px; font: inherit; background: #fff; }}
.report-tools a {{ color: var(--teal); text-decoration: none; font-weight: 700; }}
.report-tools .count {{ color: var(--muted); font-size: 12px; }}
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
.badge-filled, .badge-complete, .badge-active {{ background: #dcecdf; color: var(--green); }}
.badge-partial, .badge-shadow {{ background: #e3edf1; color: var(--teal); }}
.badge-rejected, .badge-failed, .badge-error-blocked {{ background: #f3dddd; color: var(--red); }}
.badge-warn {{ background: #f5e8c9; color: var(--yellow); }}
.badge-block, .badge-data-blocked {{ background: #f3dddd; color: var(--red); }}
.badge-no-signal {{ background: #e8edef; color: var(--muted); }}
.table-scroll {{ overflow: auto; max-height: 620px; border: 1px solid var(--line); border-radius: 6px; background: var(--panel); }}
table {{ border-collapse: collapse; width: 100%; background: var(--panel); font-size: 12px; }}
th {{ text-align: left; color: var(--muted); font-weight: 600; background: #f2f6f6; position: sticky; top: 0; }}
th, td {{ border-bottom: 1px solid #e8eeee; padding: 7px 8px; white-space: nowrap; }}
td.wrap {{ white-space: normal; min-width: 240px; overflow-wrap: anywhere; }}
.wrap-text {{ display: inline-block; white-space: normal; overflow-wrap: anywhere; max-width: 640px; }}
tbody tr:hover {{ background: #f7fbfb; }}
.empty {{ color: var(--muted); padding: 20px; text-align: center; background: var(--panel); border: 1px solid var(--line); border-radius: 6px; }}
.notice {{ background: #edf6f8; border: 1px solid #bdd8df; border-left: 4px solid var(--teal); border-radius: 6px; padding: 12px 14px; margin: 14px 0 18px; }}
.notice.warn {{ background: #fbf5e8; border-color: #e2c98f; border-left-color: var(--orange); }}
.notice strong {{ display: block; margin-bottom: 3px; }}
.two-col {{ display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }}
.three-col {{ display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 14px; }}
.strat-section {{ scroll-margin-top: 60px; margin-top: 32px; padding-top: 12px; border-top: 2px solid var(--line); }}
.strat-section h2 {{ color: var(--teal); }}
.chart-card {{ background: var(--panel); border: 1px solid var(--line); border-radius: 6px; padding: 12px; overflow-x: auto; }}
.chart-card svg {{ width: 100%; min-width: 640px; height: auto; display: block; }}
.legend-line {{ display: flex; gap: 18px; color: var(--muted); font-size: 12px; margin-top: 6px; }}
.metric-note {{ color: var(--muted); font-size: 12px; margin-top: 6px; }}
@media (max-width: 900px) {{ .two-col, .three-col {{ grid-template-columns: 1fr; }} .page {{ padding: 8px 14px 32px; }} .topbar {{ padding: 0 14px; }} }}
</style>
</head>
<body>
<div class="topbar"><div class="brand">SHORT ALPHA <span>PAPER</span></div><div class="meta"><span>{_esc(run_id)}</span>{'<span>Date: '+_esc(trade_date)+'</span>' if trade_date else ''}<span>Generated {datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M CST")}</span></div></div>
<div class="page">
<div class="page-heading"><div><div style="color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.05em;">Paper Report</div><h1>{_esc(title)}</h1></div><div class="stamp">auto-generated</div></div>
<div class="strat-nav">{strat_links}</div>
<div class="report-tools">{f'<a href="{_esc(back_link)}">← 组合总页</a>' if back_link else ''}<input id="detail-search" type="search" placeholder="筛选所有明细表：股票、状态、原因、标签…" aria-label="筛选报告明细"><span class="count" id="detail-count"></span></div>
{"".join(sections)}
</div>
<script>
(() => {{
  const input = document.getElementById('detail-search');
  const count = document.getElementById('detail-count');
  const rows = [...document.querySelectorAll('table.filterable tbody tr')];
  const apply = () => {{
    const term = input.value.trim().toLowerCase();
    let visible = 0;
    rows.forEach(row => {{
      const show = !term || row.textContent.toLowerCase().includes(term);
      row.hidden = !show;
      if (show) visible += 1;
    }});
    count.textContent = term ? `显示 ${{visible}} / ${{rows.length}} 行` : `共 ${{rows.length}} 行明细`;
  }};
  input.addEventListener('input', apply);
  apply();
}})();
</script>
</body></html>"""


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
            _esc(r.get("signal_expectation", "daily")),
            _num(r.get("current_signal_count", 0), 0),
            _num(r.get("planned_order_count", 0), 0),
            _esc(r.get("reason", "")),
        ])
    ready = int(status_df.status.eq("READY").sum()) if "status" in status_df else 0
    blocked = int(status_df.status.eq("DATA_BLOCKED").sum()) if "status" in status_df else 0
    nosig = int(status_df.status.eq("NO_SIGNAL").sum()) if "status" in status_df else 0
    observed = int(status_df.status.eq("OBSERVATION_ONLY").sum()) if "status" in status_df else 0
    return f"""<div class="section"><div class="section-title">Strategy Status<span class="sub">READY={ready} BLOCKED={blocked} NO_SIGNAL={nosig} OBSERVATION_ONLY={observed}</span></div>
{_table(["Strategy","Run State","Status","Cadence","Current Signals","T+1 Orders","Reason"], rows)}</div>"""


def _performance_metrics(history: pd.DataFrame) -> dict[str, Any]:
    if history.empty or "net_return" not in history.columns:
        return {
            "observation_days": 0, "cumulative_return": None, "max_drawdown": None,
            "positive_day_ratio": None, "latest_nav": None,
        }
    frame = history.copy()
    if "trade_date" in frame.columns:
        frame = frame.sort_values("trade_date")
    returns = pd.to_numeric(frame["net_return"], errors="coerce").dropna()
    if returns.empty:
        return {
            "observation_days": 0, "cumulative_return": None, "max_drawdown": None,
            "positive_day_ratio": None, "latest_nav": None,
        }
    nav = (1.0 + returns).cumprod()
    drawdown = nav / nav.cummax().clip(lower=1.0) - 1.0
    return {
        "observation_days": int(len(returns)),
        "cumulative_return": float(nav.iloc[-1] - 1.0),
        "max_drawdown": float(drawdown.min()),
        "positive_day_ratio": float(returns.gt(0).mean()),
        "latest_nav": float(nav.iloc[-1]),
    }


def _empty_section(title: str, note: str) -> str:
    return f'<div class="section"><div class="section-title">{_esc(title)}</div><div class="empty">{_esc(note)}</div></div>'


def _equity_chart(history: pd.DataFrame) -> str:
    if history.empty or "net_return" not in history.columns:
        return _empty_section("独立账本净值走势", "尚无日收益观测；首个可结算 session 后才会形成净值曲线。")
    frame = history.copy()
    if "trade_date" in frame.columns:
        frame = frame.sort_values("trade_date")
    returns = pd.to_numeric(frame["net_return"], errors="coerce")
    valid = returns.notna()
    frame = frame.loc[valid].reset_index(drop=True)
    returns = returns.loc[valid].reset_index(drop=True)
    if frame.empty:
        return _empty_section("独立账本净值走势", "日收益列尚无有效数值，暂时无法绘制净值曲线。")
    nav = (1.0 + returns).cumprod()
    width, height = 1040.0, 260.0
    left, right, top, bottom = 72.0, 18.0, 18.0, 42.0
    inner_w, inner_h = width - left - right, height - top - bottom
    low, high = float(nav.min()), float(nav.max())
    if abs(high - low) < 1e-12:
        low -= 0.002
        high += 0.002
    pad = max((high - low) * 0.12, 0.0005)
    low -= pad
    high += pad
    points = []
    for index, value in enumerate(nav):
        x = left + (inner_w * index / max(len(nav) - 1, 1))
        y = top + inner_h * (high - float(value)) / (high - low)
        points.append((x, y))
    path = " ".join(("M" if index == 0 else "L") + f" {x:.2f} {y:.2f}" for index, (x, y) in enumerate(points))
    dots = "".join(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="3.4"><title>NAV {nav.iloc[index]:.6f}</title></circle>' for index, (x, y) in enumerate(points))
    dates = frame.get("trade_date", pd.Series(range(len(frame)))).astype(str).str[:10]
    zero_y = top + inner_h * (high - 1.0) / (high - low)
    baseline = f'<line class="baseline" x1="{left}" x2="{width-right}" y1="{zero_y:.2f}" y2="{zero_y:.2f}" />' if top <= zero_y <= top + inner_h else ""
    return f"""<div class="section"><div class="section-title">独立账本净值走势<span class="sub">按日净收益复利，仅代表本策略 standalone paper NAV</span></div>
<div class="chart-card"><svg viewBox="0 0 {width:.0f} {height:.0f}" role="img" aria-label="策略独立账本净值走势"><style>.grid{{stroke:#dfe7e9;stroke-width:1}}.baseline{{stroke:#94a7ad;stroke-dasharray:5 4}}.equity{{fill:none;stroke:#176b87;stroke-width:3}}circle{{fill:#fff;stroke:#176b87;stroke-width:2}}text{{font:12px -apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;fill:#65747b}}</style>
<line class="grid" x1="{left}" x2="{width-right}" y1="{top}" y2="{top}"/><line class="grid" x1="{left}" x2="{width-right}" y1="{top+inner_h}" y2="{top+inner_h}"/>{baseline}
<text x="8" y="{top+4}">{high:.4f}</text><text x="8" y="{top+inner_h+4}">{low:.4f}</text>
<path class="equity" d="{path}"/>{dots}<text x="{left}" y="{height-12}">{_esc(dates.iloc[0])}</text><text x="{width-right}" y="{height-12}" text-anchor="end">{_esc(dates.iloc[-1])}</text></svg></div></div>"""


def _summary_cards(summary: dict[str, Any]) -> str:
    items = [
        ("Trade Date", summary.get("trade_date", "--")),
        ("Run State", _esc(summary.get("run_state", "--"))),
        ("Status", _esc(summary.get("strategy_status", "--"))),
        ("Strategies", _num(summary.get("strategy_count", 0), 0)),
        ("Paper Signals", _num(summary.get("signal_count", 0), 0)),
        ("Research Signals", _num(summary.get("research_signal_count", 0), 0)),
        ("Planned T+1", _num(summary.get("planned_order_count", 0), 0)),
        ("Fills", _num(summary.get("fill_count", 0), 0)),
        ("Budget Fill Ratio (Model Price)", _pct(summary.get("fill_ratio"))),
        ("Share Fill Ratio", _pct(summary.get("share_fill_ratio"))),
        ("Actual Notional / Budget", _pct(summary.get("notional_fill_ratio"))),
        ("Today Net Return", _pct(summary.get("today_net_return"), 4)),
        ("Cumulative Return", _pct(summary.get("cumulative_return"), 4)),
        ("Max Drawdown", _pct(summary.get("max_drawdown"), 4)),
        ("Standalone NAV", _num(summary.get("latest_nav"), 6)),
        ("Observation Days", _num(summary.get("observation_days", 0), 0)),
        ("Positive Days", _pct(summary.get("positive_day_ratio"), 1)),
        ("Holdings", _num(summary.get("holding_count", 0), 0)),
        ("Capital Usage", _pct(summary.get("capital_usage"), 2)),
        ("Rejected", _num(summary.get("rejected_count", 0), 0)),
        ("Data WARN", _num(summary.get("data_warn_count", 0), 0)),
    ]
    cards = "".join(
        f'<div class="card"><div class="label">{_esc(label)}</div><div class="value">{value}</div></div>'
        for label, value in items
    )
    return f"""<div class="section"><div class="section-title">Run Summary</div>
<div class="summary-grid">{cards}</div></div>"""


def _pnl_section(pnl: pd.DataFrame, strategy: str | None = None, title: str = "PnL") -> str:
    if pnl.empty:
        return _empty_section(title, "本交易日尚无可结算收益；可能是首个 session、零持仓或上一日没有计划单。")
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
    return f"""<div class="section"><div class="section-title">{_esc(title)}</div>
{_table(cols, rows)}</div>"""


def _holdings_section(holdings: pd.DataFrame, limit: int | None = None) -> str:
    if holdings.empty:
        return _empty_section("持仓明细", "本交易日没有形成持仓。")
    cols = [c for c in ["strategy_id", "stock_code", "trade_date", "weight",
                         "allocated_weight", "entry_date", "exit_date", "exit_status", "day_index",
                         "requested_notional", "filled_notional", "gross_contribution",
                         "entry_cost", "exit_cost", "net_contribution",
                         "capital_scale_factor", "capital_limit_reason", "run_state"]
            if c in holdings.columns]
    if not cols:
        cols = list(holdings.columns[:8])
    rows = []
    shown = holdings if limit is None else holdings.head(limit)
    for _, r in shown.iterrows():
        row = []
        for c in cols:
            v = r[c]
            if c in ("weight", "allocated_weight", "entry_cost", "exit_cost"):
                row.append(_pct(v))
            elif c in ("net_contribution", "gross_contribution"):
                row.append(_pct(v, 4))
            elif c in ("day_index",):
                row.append(_num(v, 0))
            elif c in ("requested_notional", "filled_notional"):
                row.append(_num(v, 2))
            else:
                row.append(_esc(str(v)))
        rows.append(row)
    label = f"前 {limit}" if limit is not None else "全部"
    return f"""<div class="section"><div class="section-title">持仓明细<span class="sub">{label} · {len(holdings):,} 行</span></div>
{_table(cols, rows)}</div>"""


def _execution_summary_section(fills: pd.DataFrame) -> str:
    if fills.empty:
        return _empty_section("成交执行汇总", "本交易日没有待结算成交记录；T+1 计划单将在下一交易日处理。")
    execution = fills.get("execution_status", pd.Series("UNKNOWN", index=fills.index)).fillna("UNKNOWN").astype(str)
    reasons = fills.get("reject_reason", pd.Series("", index=fills.index)).fillna("").astype(str)
    requested = pd.to_numeric(fills.get("requested_notional", 0.0), errors="coerce").fillna(0.0)
    filled = pd.to_numeric(fills.get("filled_notional", 0.0), errors="coerce").fillna(0.0)
    budget_fill_ratio, share_fill_ratio, notional_fill_ratio = _aggregate_fill_ratios(fills)
    cards = [
        ("Requested Notional", _num(requested.sum(), 2)),
        ("Filled Notional", _num(filled.sum(), 2)),
        ("Budget Fill Ratio (Model Price)", _pct(budget_fill_ratio, 2)),
        ("Share Fill Ratio", _pct(share_fill_ratio, 2)),
        ("Actual Notional / Budget", _pct(notional_fill_ratio, 2)),
        ("FILLED", _num(execution.eq("FILLED").sum(), 0)),
        ("PARTIAL", _num(execution.eq("PARTIAL").sum(), 0)),
        ("REJECTED", _num(execution.eq("REJECTED").sum(), 0)),
    ]
    card_html = "".join(f'<div class="card"><div class="label">{_esc(label)}</div><div class="value">{value}</div></div>' for label, value in cards)
    reason_rows = [[_esc(reason or "--"), _num(count, 0), _pct(count / len(fills), 1)] for reason, count in reasons.value_counts().items()]
    return f"""<div class="section"><div class="section-title">成交执行汇总</div><div class="summary-grid">{card_html}</div>
{_table(["Reject Reason", "Count", "Share"], reason_rows)}</div>"""


def _fills_section(fills: pd.DataFrame, limit: int | None = None) -> str:
    if fills.empty:
        return _empty_section("成交明细", "本交易日没有成交、部分成交或拒绝记录。")
    fills = _with_fill_ratios(fills)
    cols = [c for c in ["strategy_id", "stock_code", "action", "signal_date", "entry_date",
                         "execution_status", "can_enter", "reject_reason",
                         "requested_notional", "filled_notional", "requested_shares", "filled_shares",
                         "internal_shares", "fee_cny",
                         "entry_open", "entry_vwap", "entry_close", "model_entry_price",
                         "paper_fill_price", "paper_slippage_bps", "fill_ratio",
                         "share_fill_ratio", "notional_fill_ratio",
                         "capacity_notional", "filled_weight", "open_gap", "run_state"]
            if c in fills.columns]
    if not cols:
        cols = list(fills.columns[:8])
    rows = []
    shown = fills if limit is None else fills.head(limit)
    for _, r in shown.iterrows():
        row = []
        for c in cols:
            v = r[c]
            if c in ("fill_ratio", "share_fill_ratio", "notional_fill_ratio"):
                row.append(_pct(v))
            elif c in ("entry_price", "entry_open", "entry_vwap", "entry_close", "model_entry_price", "paper_fill_price"):
                row.append(_num(v, 3))
            elif c in ("requested_notional", "filled_notional", "capacity_notional"):
                row.append(_num(v, 2))
            elif c in ("requested_shares", "filled_shares", "paper_slippage_bps"):
                row.append(_num(v, 0))
            elif c in ("filled_weight", "open_gap"):
                row.append(_pct(v, 4) if isinstance(v, (int, float)) else _esc(str(v)))
            elif c in ("can_enter",):
                row.append(_status_badge("SIMULATED" if v else "REJECTED"))
            elif c in ("paper_status", "execution_status"):
                row.append(_status_badge(str(v)))
            elif c == "reject_reason":
                row.append(_esc(str(v)) if v else _status_badge("--"))
            else:
                row.append(_esc(str(v)))
        rows.append(row)
    label = f"前 {limit}" if limit is not None else "全部"
    return f"""<div class="section"><div class="section-title">成交明细<span class="sub">{label} · {len(fills):,} 行</span></div>
{_table(cols, rows)}</div>"""


def _signals_section(
    signals: pd.DataFrame,
    limit: int | None = None,
    *,
    title: str = "当日选股信号",
    empty_note: str = "策略本交易日筛选结果为 0，没有选股信号。",
) -> str:
    if signals.empty:
        return _empty_section(title, empty_note)
    show_cols = ["stock_code", "strategy_id", "strategy_version", "signal_date", "score", "rank_pct",
                  "target_weight", "hold_days", "entry_model", "known_at", "source_quality",
                  "beta_tag", "alpha_tag", "capacity_tag", "pct_change", "turnover_rate_f_pct",
                  "circ_mv_cny", "run_state", "paper_status", "planned_entry_date"]
    cols = [c for c in show_cols if c in signals.columns]
    if not cols:
        cols = list(signals.columns[:6])
    rows = []
    ordered = signals.sort_values("score", ascending=False) if "score" in signals else signals
    shown = ordered if limit is None else ordered.head(limit)
    for _, r in shown.iterrows():
        row = []
        for c in cols:
            v = r[c]
            if c in ("score",):
                row.append(_num(v, 3))
            elif c in ("rank_pct", "target_weight", "pct_change"):
                row.append(_pct(v))
            elif c in ("circ_mv_cny",):
                row.append(_num(v, 0))
            else:
                row.append(_esc(str(v)))
        rows.append(row)
    label = f"前 {limit}" if limit is not None else "全部"
    return f"""<div class="section"><div class="section-title">{_esc(title)}<span class="sub">{label} · {len(signals):,} 行，按 score 降序</span></div>
{_table(cols, rows)}</div>"""


def _observations_section(observations: pd.DataFrame) -> str:
    if observations.empty:
        return _empty_section("研究诊断 / Gate Observations", "本策略没有记录研究诊断行。")
    preferred = [
        "strategy_id", "trade_date", "strategy_version", "gate_open",
        "gate_limit_hot", "gate_trend_recovery", "gate_pcr_below_mean",
        "limit_hot", "market_trend_recovery", "pcr_z20", "n_candidates",
        "n_names", "n_industries", "n_universe", "n_top_industry", "source_quality",
    ]
    cols = [column for column in preferred if column in observations.columns]
    if not cols:
        cols = list(observations.columns[:10])
    rows = []
    ordered = observations.sort_values("trade_date") if "trade_date" in observations else observations
    for _, row in ordered.iterrows():
        cells = []
        for column in cols:
            value = row[column]
            if column in {"pcr_z20", "market_ret_20", "market_ret_5", "market_ret_20_change_5"}:
                cells.append(_num(value, 4))
            elif column.startswith("gate_") or column in {"limit_hot", "market_trend_recovery"}:
                cells.append(_status_badge("OPEN" if bool(value) else "CLOSED"))
            elif column.startswith("n_"):
                cells.append(_num(value, 0))
            else:
                cells.append(_date(value) if column == "trade_date" else _esc(value))
        rows.append(cells)
    return f"""<div class="section"><div class="section-title">研究诊断 / Gate Observations<span class="sub">{len(observations):,} 行</span></div>
{_table(cols, rows)}</div>"""


def _planned_orders_section(planned_orders: pd.DataFrame, limit: int | None = None) -> str:
    if planned_orders.empty:
        return _empty_section("T+1 计划单 / Planned T+1 Entries", "本交易日没有生成新的 T+1 计划单。")
    show_cols = [
        "stock_code", "strategy_id", "signal_date", "planned_entry_date",
        "paper_status", "run_state", "entry_model", "portfolio_weight",
        "target_weight", "score", "rank_pct", "hold_days", "known_at",
        "source_quality", "beta_tag", "alpha_tag", "capacity_tag",
    ]
    cols = [c for c in show_cols if c in planned_orders.columns]
    if not cols:
        cols = list(planned_orders.columns[:8])
    ordered = planned_orders.sort_values("score", ascending=False) if "score" in planned_orders else planned_orders
    rows = []
    shown = ordered if limit is None else ordered.head(limit)
    for _, r in shown.iterrows():
        row = []
        for c in cols:
            value = r[c]
            if c in ("portfolio_weight", "target_weight", "rank_pct"):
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
    label = f"前 {limit}" if limit is not None else "全部"
    return f"""<div class="section"><div class="section-title">T+1 计划单 / Planned T+1 Entries<span class="sub">{label} · {len(planned_orders):,} 行</span></div>
{_table(cols, rows)}</div>"""


def _session_notice(
    signals: pd.DataFrame,
    research_signals: pd.DataFrame,
    planned_orders: pd.DataFrame,
    fills: pd.DataFrame,
    manifest: dict[str, Any],
) -> str:
    if signals.empty and research_signals.empty and planned_orders.empty:
        return (
            '<div class="notice warn"><strong>本交易日没有生成信号</strong>'
            '任务已完成，但策略筛选结果为 0；因此计划单、成交、持仓和收益为空是预期结果，不代表流水线失败。</div>'
        )
    if signals.empty and not research_signals.empty and planned_orders.empty:
        return (
            '<div class="notice"><strong>本交易日仅生成研究观察信号</strong>'
            f'当前有 {len(research_signals):,} 行研究/零权重信号；它们不会生成计划单。'
            '页面中的可交易信号为空是 evaluation_mode 或风险预算设置导致的预期结果。</div>'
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


def _book_notice(
    session_dirs: list[Path],
    planned_orders: pd.DataFrame,
    fills: pd.DataFrame,
    status_df: pd.DataFrame,
    *,
    book_name: str = "",
    manifest: dict[str, Any] | None = None,
) -> str:
    if not session_dirs:
        return '<div class="notice warn"><strong>尚无已提交 session</strong>当前账本没有可展示的不可变 session 产物。</div>'
    observation_only = int(status_df.get("status", pd.Series(dtype=str)).eq("OBSERVATION_ONLY").sum())
    strategy_count = int(status_df["strategy_id"].nunique()) if "strategy_id" in status_df else 0
    book_kind = (manifest or {}).get("book_kind")
    if not book_kind:
        for session_dir in session_dirs:
            session_manifest = session_dir / "manifest.json"
            if not session_manifest.is_file():
                continue
            book_kind = read_json_dict(session_manifest, default={}).get("book_kind")
            if book_kind:
                break
    if strategy_count > 1 and book_kind == "REHEARSAL":
        return (
            '<div class="notice warn"><strong>REHEARSAL 演练账本提示</strong>'
            f'当前目录是 REHEARSAL 演练账本，包含 {strategy_count:,} 个策略；'
            '它仅用于诊断，不能作为正式 FORWARD 组合结果。'
            '正式运行请使用统一组合盘 <code>unified_portfolio_v1</code>。</div>'
        )
    if not fills.empty:
        return (
            '<div class="notice"><strong>账本生命周期口径</strong>'
            'fills、持仓和 PnL 来自上一 session 的 T+1 计划单；当日 signals / planned orders 是新生成候选。'
            f'{" 当前含 " + str(observation_only) + " 个仅观察策略。" if observation_only else ""}</div>'
        )
    if not planned_orders.empty:
        return (
            '<div class="notice"><strong>本账本有待结算 T+1 计划单</strong>'
            f'当前 {len(planned_orders):,} 笔计划单尚未形成成交；首日或结算日前 fills、持仓和 PnL 为空是预期结果。'
            f'{" 当前含 " + str(observation_only) + " 个仅观察策略。" if observation_only else ""}</div>'
        )
    return (
        '<div class="notice warn"><strong>当前无可交易计划单</strong>'
        f'本账本 {len(session_dirs):,} 个 session 没有留下待结算订单；请结合 Strategy Status 区分 NO_SIGNAL、OBSERVATION_ONLY 和 NOT_RUN。'
        '</div>'
    )


def _manifest_section(manifest: dict[str, Any], evidence_class: str) -> str:
    if not manifest:
        return ""
    execution = manifest.get("execution_contract") or {}
    regime = manifest.get("regime_check") or {}
    fields = [
        ("Session Status", manifest.get("status")),
        ("Book Kind", manifest.get("book_kind")),
        ("Evidence Class", evidence_class),
        ("Created At", manifest.get("created_at")),
        ("Data Release SHA256", manifest.get("data_release_id")),
        ("Config SHA256", manifest.get("config_sha256")),
        ("Previous Session", manifest.get("previous_session")),
        ("Accounting Schema", manifest.get("accounting_schema_version")),
        ("Execution Contract", canonical_json_dumps(execution, ensure_ascii=False, sort_keys=True, sanitize_non_finite=True)),
        ("Regime Application", regime.get("application")),
        ("Regime Health", regime.get("health_status")),
    ]
    rows = [[_esc(label), f'<span class="wrap-text">{_esc(value)}</span>'] for label, value in fields if value not in (None, "")]
    artifacts = manifest.get("artifacts") or {}
    artifact_rows = [[_esc(name), f'<span class="wrap-text">{_esc(digest)}</span>'] for name, digest in sorted(artifacts.items())]
    artifact_section = _table(["Artifact", "SHA256"], artifact_rows) if artifact_rows else ""
    unit_rows = _unit_contract_rows(manifest)
    unit_section = (
        '<div class="section-title" style="margin-top:16px">数据警告与单位口径'
        '<span class="sub">生效单位优先；旧 manifest 记录仅作不可变审计证据</span></div>'
        + _table(["Dataset", "Status", "Effective Units", "Recorded Units (if corrected)"], unit_rows)
        if unit_rows else ""
    )
    return f"""<div class="section"><div class="section-title">运行契约与不可变证据<span class="sub">来源：session manifest</span></div>
<div class="two-col"><div>{_table(["Field", "Value"], rows)}</div><div>{artifact_section}</div></div>{unit_section}</div>"""


def _strategy_detail_section(
    sid: str,
    pnl: pd.DataFrame,
    signals: pd.DataFrame,
    research_signals: pd.DataFrame,
    observations: pd.DataFrame,
    planned_orders: pd.DataFrame,
    fills: pd.DataFrame,
    holdings: pd.DataFrame,
    data_health: pd.DataFrame,
    *,
    status_row: dict[str, Any] | None = None,
    compact_empty: bool = False,
) -> str:
    parts = []
    s_pnl = pnl[pnl["strategy_id"].eq(sid)] if "strategy_id" in pnl else pnl
    if not s_pnl.empty:
        total_ret = float(s_pnl["net_return"].sum()) if "net_return" in s_pnl else 0.0
        cls = "pos" if total_ret > 0 else ("neg" if total_ret < 0 else "")
        parts.append(f'<div class="card" style="margin-bottom:12px;"><div class="label">Cumulative Net Return</div><div class="value {cls}">{_pct(total_ret, 4)}</div></div>')
    if not compact_empty or not s_pnl.empty:
        parts.append(_pnl_section(s_pnl))
    s_signals = signals[signals["strategy_id"].eq(sid)] if "strategy_id" in signals else signals
    if not compact_empty or not s_signals.empty:
        parts.append(_signals_section(s_signals))
    s_research = research_signals[research_signals["strategy_id"].eq(sid)] if "strategy_id" in research_signals else research_signals
    if not compact_empty or not s_research.empty:
        parts.append(_signals_section(
            s_research, title="研究观察信号",
            empty_note="本策略没有零权重/研究观察信号；这不等同于可交易信号为 0。",
        ))
    s_observations = observations[observations["strategy_id"].eq(sid)] if "strategy_id" in observations else observations
    if not compact_empty or not s_observations.empty:
        parts.append(_observations_section(s_observations))
    s_orders = planned_orders[planned_orders["strategy_id"].eq(sid)] if "strategy_id" in planned_orders else planned_orders
    if not compact_empty or not s_orders.empty:
        parts.append(_planned_orders_section(s_orders))
    s_fills = fills[fills["strategy_id"].eq(sid)] if "strategy_id" in fills else fills
    if not compact_empty or not s_fills.empty:
        parts.append(_execution_summary_section(s_fills))
        parts.append(_fills_section(s_fills))
    s_holdings = holdings[holdings["strategy_id"].eq(sid)] if "strategy_id" in holdings else holdings
    if not compact_empty or not s_holdings.empty:
        parts.append(_holdings_section(s_holdings))
    if compact_empty:
        has_data = any(not frame.empty for frame in (
            s_pnl, s_signals, s_research, s_observations, s_orders, s_fills, s_holdings,
        ))
        if not has_data:
            status = str((status_row or {}).get("status") or "NO_DATA")
            reason = str((status_row or {}).get("reason") or "未记录策略状态")
            cadence = str((status_row or {}).get("signal_expectation") or "daily")
            parts.append(
                '<div class="notice"><strong>当前策略状态</strong>'
                f'{_status_badge(status)} 当前没有可展示的数据区块；'
                f'原因：{_esc(reason)}；信号周期：{_esc(cadence)}。</div>'
            )
        elif s_fills.empty and s_holdings.empty and s_pnl.empty:
            parts.append(
                '<div class="notice"><strong>策略生命周期</strong>'
                '当前已有信号/研究观察或计划单，但尚未形成成交、持仓或可结算 PnL。</div>'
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
    research_signals = pd.DataFrame()
    research_observations = pd.DataFrame()
    planned_orders = pd.DataFrame()
    fills = pd.DataFrame()
    holdings = pd.DataFrame()
    pnl = pd.DataFrame()
    hp = session_dir / "data_health.parquet"
    if hp.exists():
        health = pd.read_parquet(hp)
    sp = session_dir / "strategy_status.csv"
    if sp.exists():
        status_df = _read_csv_or_empty(sp)
    dp = session_dir / "deviation_summary.csv"
    if dp.exists():
        s = _read_csv_or_empty(dp)
        if not s.empty:
            summary_row = s.iloc[0].to_dict()
    sigp = session_dir / "signals.parquet"
    if sigp.exists():
        signals = pd.read_parquet(sigp)
    rsp = session_dir / "research_signals.parquet"
    if rsp.exists():
        research_signals = pd.read_parquet(rsp)
    rop = session_dir / "research_observations.parquet"
    if rop.exists():
        research_observations = pd.read_parquet(rop)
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
        list(planned_orders["strategy_id"].unique() if "strategy_id" in planned_orders else []) +
        list(research_signals["strategy_id"].unique() if "strategy_id" in research_signals else []) +
        list(research_observations["strategy_id"].unique() if "strategy_id" in research_observations else [])
    )) or ["unknown"]
    book_dir = next(
        (parent.parent for parent in session_dir.parents if parent.name == "sessions"),
        session_dir.parent.parent,
    )
    portfolio_history = pd.DataFrame()
    portfolio_path = book_dir / "paper_portfolio_daily_pnl.parquet"
    if portfolio_path.exists():
        portfolio_history = pd.read_parquet(portfolio_path)
    session_portfolio_path = session_dir / "portfolio_daily_pnl.parquet"
    if session_portfolio_path.is_file():
        session_portfolio = pd.read_parquet(session_portfolio_path)
        if not session_portfolio.empty:
            portfolio_history = pd.concat([portfolio_history, session_portfolio], ignore_index=True)
            portfolio_history["trade_date"] = pd.to_datetime(portfolio_history["trade_date"])
            portfolio_history = portfolio_history.drop_duplicates("trade_date", keep="last")
    strategy_history = pd.DataFrame()
    history_path = book_dir / "paper_daily_pnl.parquet"
    if history_path.exists():
        strategy_history = pd.read_parquet(history_path)
    standalone = not session_portfolio_path.is_file() and len(strategy_ids) == 1
    history = strategy_history if standalone else portfolio_history
    if "trade_date" in history.columns:
        history = history[pd.to_datetime(history["trade_date"], errors="coerce").le(pd.Timestamp(trade_date))]
    performance = _performance_metrics(history)
    current_performance = portfolio_history
    if "trade_date" in current_performance.columns:
        current_performance = current_performance[
            pd.to_datetime(current_performance["trade_date"], errors="coerce").eq(pd.Timestamp(trade_date))
        ]
    if standalone:
        current_performance = pnl
    budget_fill_ratio, share_fill_ratio, notional_fill_ratio = _aggregate_fill_ratios(fills)
    execution = fills.get("execution_status", pd.Series(dtype=str)).fillna("UNKNOWN").astype(str)
    summary_row.update(performance)
    summary_row.update({
        "strategy_count": len([sid for sid in strategy_ids if sid != "unknown"]),
        "signal_count": len(signals),
        "research_signal_count": len(research_signals),
        "planned_order_count": len(planned_orders),
        "fill_count": len(fills),
        "holding_count": len(holdings),
        "fill_ratio": budget_fill_ratio,
        "share_fill_ratio": share_fill_ratio,
        "notional_fill_ratio": notional_fill_ratio,
        "rejected_count": int(execution.eq("REJECTED").sum()),
        "data_warn_count": int(health.get("status", pd.Series(dtype=str)).eq("WARN").sum()) + sum(
            str(read.get("status", "")).upper() == "WARN" or bool(read.get("issues"))
            for read in ((manifest.get("data_snapshot") or {}).get("reads") or [])
        ),
        "run_state": ", ".join(sorted(status_df.get("run_state", pd.Series(dtype=str)).dropna().astype(str).unique())) or "--",
        "strategy_status": ", ".join(sorted(status_df.get("status", pd.Series(dtype=str)).dropna().astype(str).unique())) or manifest.get("status", "--"),
        "today_net_return": float(pd.to_numeric(current_performance["net_return"], errors="coerce").sum(min_count=1))
        if not current_performance.empty and "net_return" in current_performance else None,
        "capital_usage": float(pd.to_numeric(current_performance["capital_usage"], errors="coerce").sum())
        if not current_performance.empty and "capital_usage" in current_performance else 0.0,
    })
    evidence_class = session_evidence_class(session_dir)
    sections = []
    sections.append(_summary_cards(summary_row))
    sections.append(_session_notice(signals, research_signals, planned_orders, fills, manifest))
    sections.append(_equity_chart(history))
    if not history.empty:
        sections.append(_pnl_section(history, title="历史日收益与资金使用"))
    sections.append(_manifest_section(manifest, evidence_class))
    sections.append(_health_section(health))
    sections.append(_status_section(status_df))
    sections.append('<div class="section-title" style="margin-top:28px;">Strategy Details</div>')
    for sid in strategy_ids:
        if sid == "unknown":
            continue
        sections.append(_strategy_detail_section(
            sid, pnl, signals, research_signals, research_observations,
            planned_orders, fills, holdings, health,
        ))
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
        back_link=(f"../../../../candidate-index/trade_date={trade_date}/index.html"
                   if len(session_dir.parents) > 3 and session_dir.parents[3].name == "candidate-state" else None),
    )
    out = session_dir / "paper_report.html"
    atomic_write_text(out, html_content)
    return out


def generate_paper_book_report(book_dir: Path, run_id: str = "paper") -> Path:
    """Generate an HTML report for a consolidated paper book directory."""
    session_dirs = sorted(
        (book_dir / "sessions").glob("trade_date=*")
    ) if (book_dir / "sessions").exists() else []
    rollup_files = {
        "paper_signal_log.parquet": "signals",
        "paper_order_log.parquet": "planned_orders",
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
    data["research_signals"] = pd.DataFrame()
    data["research_observations"] = pd.DataFrame()
    status_frames: list[pd.DataFrame] = []
    manifest_warn_count = 0
    for session_dir in session_dirs:
        status_path = session_dir / "strategy_status.csv"
        if status_path.exists():
            status = _read_csv_or_empty(status_path)
            if not status.empty:
                status_frames.append(status)
        for artifact, key in (("research_signals.parquet", "research_signals"), ("research_observations.parquet", "research_observations")):
            path = session_dir / artifact
            if path.exists():
                try:
                    frame = pd.read_parquet(path)
                    if not frame.empty:
                        data[key] = pd.concat([data[key], frame], ignore_index=True)
                except (OSError, ValueError):
                    pass
        session_manifest = session_dir / "manifest.json"
        if session_manifest.exists():
            try:
                payload = json.loads(session_manifest.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    manifest_warn_count += sum(
                        str(read.get("status", "")).upper() == "WARN" or bool(read.get("issues"))
                        for read in ((payload.get("data_snapshot") or {}).get("reads") or [])
                        if isinstance(read, dict)
                    )
            except (OSError, json.JSONDecodeError):
                pass
    status_df = pd.concat(status_frames, ignore_index=True) if status_frames else pd.DataFrame()
    summary: dict[str, Any] = {}
    rp = book_dir / "paper_rollup_summary.csv"
    if rp.exists():
        s = _read_csv_or_empty(rp)
        if not s.empty:
            summary = s.iloc[0].to_dict()
    manifest: dict[str, Any] = {}
    mp = book_dir / "manifest.json"
    if mp.exists():
        try:
            loaded_manifest = json.loads(mp.read_text(encoding="utf-8"))
            if isinstance(loaded_manifest, dict):
                manifest = loaded_manifest
        except (OSError, json.JSONDecodeError):
            pass
    strategy_ids = sorted(set(
        [s["strategy_id"] for s in manifest.get("strategies", [])]
        + (status_df["strategy_id"].astype(str).tolist() if "strategy_id" in status_df else [])
        + (data["signals"]["strategy_id"].astype(str).tolist() if "strategy_id" in data["signals"] else [])
        + (data["research_signals"]["strategy_id"].astype(str).tolist() if "strategy_id" in data["research_signals"] else [])
        + (data["research_observations"]["strategy_id"].astype(str).tolist() if "strategy_id" in data["research_observations"] else [])
    ))
    portfolio_history = pd.DataFrame()
    portfolio_path = book_dir / "paper_portfolio_daily_pnl.parquet"
    if portfolio_path.exists():
        portfolio_history = pd.read_parquet(portfolio_path)
    history = portfolio_history if not portfolio_history.empty else data.get("pnl", pd.DataFrame())
    sections = []
    sections.append(f"""<div class="summary-grid">
<div class="card"><div class="label">Sessions</div><div class="value">{len(session_dirs)}</div></div>
<div class="card"><div class="label">Last Trade Date</div><div class="value">{_esc(summary.get("last_trade_date", "--"))}</div></div>
<div class="card"><div class="label">Strategies</div><div class="value">{len(strategy_ids)}</div></div>
<div class="card"><div class="label">Paper Signals</div><div class="value">{len(data.get("signals", pd.DataFrame()))}</div></div>
<div class="card"><div class="label">Research Signals</div><div class="value">{len(data.get("research_signals", pd.DataFrame()))}</div></div>
</div>""")
    sections.append(_book_notice(
        session_dirs,
        data.get("planned_orders", pd.DataFrame()),
        data.get("fills", pd.DataFrame()),
        status_df,
        book_name=book_dir.name,
        manifest=manifest,
    ))
    if manifest_warn_count:
        sections.append(
            f'<div class="notice warn"><strong>数据源警告 {manifest_warn_count:,} 条</strong>'
            '以下警告来自各 session manifest 的实际读取记录；不能只看 rollup 的 PASS 行。</div>'
        )
    sections.append(_status_section(status_df))
    if "health" in data and not data["health"].empty:
        sections.append(_health_section(data["health"]))
    if not history.empty:
        sections.append(_equity_chart(history))
        sections.append(_pnl_section(history, title="历史组合收益与资金使用"))
    if "fills" in data and not data["fills"].empty:
        sections.append(_execution_summary_section(data["fills"]))
    if "holdings" in data and not data["holdings"].empty:
        sections.append(_holdings_section(data["holdings"], limit=100))
    status_rows: dict[str, dict[str, Any]] = {}
    if not status_df.empty and "strategy_id" in status_df:
        for _, row in status_df.drop_duplicates("strategy_id", keep="last").iterrows():
            status_rows[str(row["strategy_id"])] = row.to_dict()
    for sid in strategy_ids:
        sections.append(_strategy_detail_section(
            sid,
            data.get("pnl", pd.DataFrame()),
            data.get("signals", pd.DataFrame()),
            data.get("research_signals", pd.DataFrame()),
            data.get("research_observations", pd.DataFrame()),
            data.get("planned_orders", pd.DataFrame()),
            data.get("fills", pd.DataFrame()),
            data.get("holdings", pd.DataFrame()),
            data.get("health", pd.DataFrame()),
            status_row=status_rows.get(sid),
            compact_empty=True,
        ))
    session_summaries = []
    for sd in session_dirs:
        td = sd.name.replace("trade_date=", "")
        dp = sd / "deviation_summary.csv"
        summ = {}
        if dp.exists():
            s = _read_csv_or_empty(dp)
            if not s.empty:
                summ = s.iloc[0].to_dict()
        session_summaries.append([
            _esc(td),
            _num(summ.get("signal_count", 0), 0),
            _num(summ.get("simulated_order_count", 0), 0),
            _pct(summ.get("fill_ratio", 0)),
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
    atomic_write_text(out, html_content)
    return out
