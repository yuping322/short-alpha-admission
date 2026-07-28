#!/usr/bin/env python3
"""Build a read-only daily index for the isolated candidate paper books."""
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

import pandas as pd

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))

from short_alpha_admission.config import load_config
from short_alpha_admission.paper_evidence import session_evidence_class
from short_alpha_admission.paper_report import generate_paper_session_report


def _clean(value: Any) -> Any:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _text(value: Any, default: str = "") -> str:
    value = _clean(value)
    return default if value is None else str(value)


def _number(value: Any, digits: int = 0) -> str:
    value = _clean(value)
    if value is None:
        return "—"
    try:
        return f"{float(value):,.{digits}f}"
    except (TypeError, ValueError):
        return _text(value)


def _percent(value: Any, digits: int = 1) -> str:
    value = _clean(value)
    return "—" if value is None else f"{float(value) * 100:.{digits}f}%"


def _ratio(numerator: float, denominator: float) -> float | None:
    return numerator / denominator if denominator else None


def _read_status(session: Path, strategy_id: str) -> tuple[str, str, str, dict[str, Any]]:
    status = session / "strategy_status.csv"
    manifest = session / "manifest.json"
    run_state, state_status, reason = "UNKNOWN", "UNKNOWN", ""
    errors: list[str] = []
    if status.exists():
        try:
            frame = pd.read_csv(status)
            if frame.empty:
                errors.append("empty_strategy_status")
            else:
                row = frame.iloc[0]
                strategy_id = _text(row.get("strategy_id"), strategy_id)
                run_state = _text(row.get("run_state"), run_state)
                state_status = _text(row.get("status"), state_status)
                reason = _text(row.get("reason"))
        except Exception as exc:
            errors.append(f"invalid_strategy_status:{type(exc).__name__}")
    else:
        errors.append("missing_strategy_status")
    payload: dict[str, Any] = {}
    if manifest.exists():
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                payload = {"status": "INVALID"}
                errors.append("invalid_manifest_shape")
        except (OSError, json.JSONDecodeError):
            payload = {"status": "INVALID"}
            errors.append("invalid_manifest_json")
    else:
        errors.append("missing_manifest")
    return strategy_id, run_state, state_status, {"reason": reason, "manifest": payload, "errors": errors}


def _book_row(book: Path, strategy_id: str, trade_date: str, index_dir: Path) -> dict[str, Any]:
    session = book / "sessions" / f"trade_date={trade_date}"
    strategy_id, run_state, status, state = _read_status(session, strategy_id)
    errors = list(state["errors"])
    frames: dict[str, pd.DataFrame] = {}
    for artifact in ("signals", "planned_orders", "fills"):
        path = session / f"{artifact}.parquet"
        if path.exists():
            try:
                frames[artifact] = pd.read_parquet(path)
            except Exception as exc:
                frames[artifact] = pd.DataFrame()
                errors.append(f"invalid_{artifact}:{type(exc).__name__}")
        else:
            frames[artifact] = pd.DataFrame()
            errors.append(f"missing_{artifact}")
    signals = frames["signals"]
    planned_orders = frames["planned_orders"]
    fills = frames["fills"]
    execution = fills.get("execution_status", pd.Series(dtype=str)).fillna("UNKNOWN").astype(str)
    rejects = fills.get("reject_reason", pd.Series(dtype=str)).fillna("").astype(str)
    run_states = fills.get("run_state", pd.Series(dtype=str)).fillna(run_state).astype(str)
    lot = rejects.eq("LOT_TOO_SMALL")
    active = run_states.eq("ACTIVE")
    requested = pd.to_numeric(fills.get("requested_notional", pd.Series(dtype=float)), errors="coerce").fillna(0)
    filled = pd.to_numeric(fills.get("filled_notional", pd.Series(dtype=float)), errors="coerce").fillna(0)

    net_return: float | None = None
    for name in ("daily_pnl.parquet", "portfolio_daily_pnl.parquet"):
        path = session / name
        if not path.exists():
            continue
        try:
            pnl = pd.read_parquet(path)
        except Exception as exc:
            errors.append(f"invalid_{name}:{type(exc).__name__}")
            continue
        for column in ("net_return", "portfolio_net_return", "portfolio_return", "portfolio_contribution"):
            if column in pnl.columns and not pnl[column].dropna().empty:
                net_return = _clean(pnl[column].dropna().iloc[-1])
                break
        if net_return is not None:
            break

    report = session / "paper_report.html"
    if not report.exists() and _text(state["manifest"].get("status")) == "COMPLETE":
        try:
            generate_paper_session_report(session, run_id=book.name)
        except Exception as exc:
            errors.append(f"report_generation_failed:{type(exc).__name__}")
    report_link = ""
    if report.exists():
        report_link = Path(os.path.relpath(report, start=index_dir)).as_posix()
    else:
        errors.append("missing_report")
    return {
        "strategy_id": strategy_id,
        "book_id": book.name,
        "run_state": run_state,
        "status": status,
        "reason": state["reason"],
        "session_status": _text(state["manifest"].get("status"), "MISSING"),
        "evidence_class": session_evidence_class(session),
        "signals": int(len(signals)),
        "planned_orders": int(len(planned_orders)),
        "fills": int(len(fills)),
        "first_session": state["manifest"].get("previous_session") in (None, "", {}),
        "execution_status": dict(Counter(execution)),
        "lot_too_small": int(lot.sum()),
        "active_lot_too_small": int((lot & active).sum()),
        "shadow_lot_too_small": int((lot & ~active).sum()),
        "active_requested_notional": float(requested[active].sum()),
        "active_filled_notional": float(filled[active].sum()),
        "active_fill_ratio": _ratio(float(filled[active].sum()), float(requested[active].sum())),
        "net_return": net_return,
        "report_link": report_link,
        "errors": sorted(set(errors)),
    }


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def build_index(
    output_root: Path,
    book_prefix: str,
    trade_date: str,
    profile: Path,
    index_root: Path | None = None,
    *,
    refresh_reports: bool = False,
) -> dict[str, Any]:
    output_root = output_root.expanduser().resolve()
    profile = profile.expanduser().resolve()
    index_root = (index_root or output_root.parent / "candidate-index").expanduser().resolve()
    expected = [item.strategy_id for item in load_config(profile).allocations if item.enabled]
    books = {name: output_root / f"{book_prefix}_{name}" for name in expected}
    for book in output_root.glob(f"{book_prefix}_*"):
        if book.is_dir() and book.name.removeprefix(f"{book_prefix}_") not in books:
            books[book.name.removeprefix(f"{book_prefix}_")] = book
    rows = [_book_row(books[name], name, trade_date, index_root / f"trade_date={trade_date}") for name in sorted(books)]
    summary = {
        "strategy_count": len(rows),
        "session_status_counts": dict(Counter(row["session_status"] for row in rows)),
        "evidence_class_counts": dict(Counter(row["evidence_class"] for row in rows)),
        "run_state_counts": dict(Counter(row["run_state"] for row in rows)),
        "status_counts": dict(Counter(row["status"] for row in rows)),
        "signals": sum(row["signals"] for row in rows),
        "planned_orders": sum(row["planned_orders"] for row in rows),
        "fills": sum(row["fills"] for row in rows),
        "first_sessions": sum(row["first_session"] for row in rows),
        "lot_too_small": sum(row["lot_too_small"] for row in rows),
        "active_lot_too_small": sum(row["active_lot_too_small"] for row in rows),
        "reports": sum(bool(row["report_link"]) for row in rows),
        "error_count": sum(bool(row["errors"]) for row in rows),
    }
    payload = {"schema_version": "candidate_index/1.2", "trade_date": trade_date, "book_prefix": book_prefix, "summary": summary, "rows": rows}
    daily_dir = index_root / f"trade_date={trade_date}"
    _write(daily_dir / "index.json", json.dumps(payload, ensure_ascii=False, indent=2, default=_clean) + "\n")
    if refresh_reports:
        for _, book in sorted(books.items()):
            session = book / "sessions" / f"trade_date={trade_date}"
            if _text(next((row["session_status"] for row in rows if row["book_id"] == book.name), "")) == "COMPLETE":
                try:
                    generate_paper_session_report(session, run_id=book.name)
                except Exception as exc:
                    for row in rows:
                        if row["book_id"] == book.name:
                            row["errors"] = sorted(set(row["errors"] + [f"report_generation_failed:{type(exc).__name__}"]))
                            break
        summary["error_count"] = sum(bool(row["errors"]) for row in rows)
        _write(daily_dir / "index.json", json.dumps(payload, ensure_ascii=False, indent=2, default=_clean) + "\n")

    table_rows = []
    for row in rows:
        report = f'<a href="{html.escape(row["report_link"], quote=True)}">HTML</a>' if row["report_link"] else "—"
        table_rows.append(
            "<tr>" + "".join([
                f'<td>{html.escape(row["strategy_id"])}</td>',
                f'<td><span class="badge">{html.escape(row["run_state"])}</span></td>',
                f'<td>{html.escape(row["status"])}</td>',
                f'<td>{html.escape(row["session_status"])}</td>',
                f'<td>{html.escape(row["evidence_class"])}</td>',
                f'<td>{row["signals"]:,}</td>', f'<td>{row["planned_orders"]:,}</td>',
                f'<td>{row["fills"]:,}</td>', f'<td>{row["lot_too_small"]:,}</td>',
                f'<td>{row["active_lot_too_small"]:,}</td>', f'<td>{_percent(row["active_fill_ratio"])}</td>',
                f'<td>{_percent(row["net_return"], 3)}</td>', f'<td>{report}</td>',
                f'<td>{html.escape(", ".join(row["errors"])) or "—"}</td>',
            ]) + "</tr>"
        )
    cards = " ".join(f'<span><b>{html.escape(str(label))}</b> {html.escape(str(value))}</span>' for label, value in [
        ("策略", summary["strategy_count"]), ("完成", summary["session_status_counts"].get("COMPLETE", 0)),
        ("同日 forward", summary["evidence_class_counts"].get("same_day_forward", 0)),
        ("历史补跑", summary["evidence_class_counts"].get("historical_catchup", 0)),
        ("signals", f'{summary["signals"]:,}'), ("planned T+1", f'{summary["planned_orders"]:,}'),
        ("fills", f'{summary["fills"]:,}'), ("LOT_TOO_SMALL", f'{summary["lot_too_small"]:,}'),
        ("ACTIVE LOT_TOO_SMALL", f'{summary["active_lot_too_small"]:,}'), ("HTML", f'{summary["reports"]}/{summary["strategy_count"]}'),
        ("错误策略", summary["error_count"]),
    ])
    first_session_note = f'本批 {summary["strategy_count"]} 个账本均为首个 session：本日生成的计划单在下一交易日结算，因此当日 fills / PnL 为 0 是预期结果。' if summary["first_sessions"] == summary["strategy_count"] and summary["fills"] == 0 else "fills 只结算上一 session 的计划单；当日 signals / planned T+1 才是本日新产出。"
    document = f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>候选盘总索引 {html.escape(trade_date)}</title><style>body{{font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:#17242b;background:#f5f7f8;margin:0}}main{{max-width:1600px;margin:auto;padding:24px}}h1{{margin:0 0 4px}}.note{{color:#63737b;margin-bottom:8px}}.notice{{background:#edf6f8;border:1px solid #bdd8df;border-left:4px solid #176b87;padding:10px 12px;margin:12px 0}}.cards{{display:flex;flex-wrap:wrap;gap:8px;margin:14px 0}}.cards span{{background:#fff;border:1px solid #d8e1e4;border-radius:6px;padding:8px 12px}}.table{{overflow:auto;max-height:78vh;background:#fff;border:1px solid #d8e1e4}}table{{border-collapse:collapse;width:100%;font-size:12px}}th{{position:sticky;top:0;background:#eef3f4;color:#52656c;text-align:left}}th,td{{padding:7px 9px;border-bottom:1px solid #e8eeee;white-space:nowrap}}tbody tr:hover{{background:#f0f8f8}}.badge{{font-weight:600;color:#176b58}}</style></head><body><main><h1>候选盘总索引 · {html.escape(trade_date)}</h1><div class="note">只读汇总：本日信号、T+1 计划单、成交统计、证据类别、硬门槛告警和每个策略的 HTML 报告。</div><div class="notice">{html.escape(first_session_note)}</div><div class="cards">{cards}</div><div class="table"><table><thead><tr><th>策略</th><th>run_state</th><th>status</th><th>session</th><th>证据类别</th><th>signals</th><th>planned T+1</th><th>fills</th><th>LOT_TOO_SMALL</th><th>ACTIVE LOT_TOO_SMALL</th><th>ACTIVE fill ratio</th><th>net return</th><th>报告</th><th>错误</th></tr></thead><tbody>{''.join(table_rows)}</tbody></table></div></main></body></html>'''
    _write(daily_dir / "index.html", document)

    # Keep a small root index and a stable latest path for operators.
    date_dirs = sorted(p.name.removeprefix("trade_date=") for p in index_root.glob("trade_date=*") if p.is_dir())
    latest_date = date_dirs[-1]
    links = "".join(f'<li><a href="trade_date={html.escape(day)}/index.html">{html.escape(day)}</a></li>' for day in reversed(date_dirs))
    root_document = f'<!doctype html><meta charset="utf-8"><title>候选盘索引</title><h1>候选盘每日索引</h1><p>最新：<a href="trade_date={html.escape(latest_date)}/index.html">{html.escape(latest_date)}</a></p><ul>{links}</ul>'
    _write(index_root / "index.html", root_document)
    _write(index_root / "latest.html", f'<!doctype html><meta http-equiv="refresh" content="0; url=trade_date={html.escape(latest_date)}/index.html"><a href="trade_date={html.escape(latest_date)}/index.html">打开最新候选盘索引</a>')
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description="Build a daily HTML index for candidate paper books")
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--book-prefix", required=True)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--trade-date", required=True)
    parser.add_argument("--index-root", type=Path)
    parser.add_argument("--refresh-reports", action="store_true", help="Rebuild all COMPLETE session reports from immutable artifacts")
    args = parser.parse_args()
    result = build_index(
        args.output_root,
        args.book_prefix,
        args.trade_date,
        args.profile,
        args.index_root,
        refresh_reports=args.refresh_reports,
    )
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    return 0 if result["summary"]["error_count"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
