from __future__ import annotations

import html
import json
import webbrowser
from pathlib import Path

from short_alpha_admission.artifacts.baseline import compare_baseline, register_baseline
from short_alpha_admission.config import AppConfig
from short_alpha_admission.infrastructure.paths import canonical_output_root
from short_alpha_admission.paper.report import generate_paper_book_report
from short_alpha_admission.plugins.resources import extension_resource
from short_alpha_admission.reporting.builder import build_views
from short_alpha_admission.reporting.renderer import render_packet
from short_alpha_admission.reporting.source import RunSource
from short_alpha_admission.workflows.paper import book_status


def latest_daily_manifest(project_root: Path) -> Path | None:
    manifests = sorted(canonical_output_root(project_root).glob("daily/trade_date=*/manifest.json"))
    return manifests[-1] if manifests else None


def _run_dir(project_root: Path, run_id: str) -> Path:
    candidates = [
        canonical_output_root(project_root) / "runs" / run_id,
        canonical_output_root(project_root) / "paper" / run_id,
    ]
    for candidate in candidates:
        if (candidate / "manifest.json").is_file():
            return candidate
    raise FileNotFoundError(f"run is not available: {run_id}")


def build_packet(project_root: Path, run_id: str, app: AppConfig) -> Path:
    run_dir = _run_dir(project_root, run_id)
    source = RunSource.open(run_dir, verify_hashes=app.review.verify_hashes)
    views = build_views(source, None, extension_resource("strategy_cards"))
    output = canonical_output_root(project_root) / "reviews" / source.run_id
    if output.exists() and any(output.iterdir()):
        if not app.review.overwrite_generated:
            raise FileExistsError(f"review packet already exists: {output}")
        import shutil
        shutil.rmtree(output)
    render_packet(views, output)
    return output / "index.html"


def build_daily_review(
    project_root: Path, app: AppConfig, *, book_id: str | None = None,
    trade_date: str | None = None,
) -> Path:
    root = canonical_output_root(project_root)
    if trade_date is not None:
        trade_date = str(trade_date)[:10]
        dated_manifest = root / "daily" / f"trade_date={trade_date}" / "manifest.json"
        manifest_path = dated_manifest if dated_manifest.is_file() else latest_daily_manifest(project_root)
    else:
        manifest_path = latest_daily_manifest(project_root)
        if manifest_path is not None:
            daily_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            trade_date = str(daily_manifest.get("trade_date") or manifest_path.parent.name.removeprefix("trade_date="))
        else:
            trade_date = "latest"
    ids = [book_id or app.daily.portfolio_book]
    books = [book_status(root / "paper" / item) for item in ids]
    output = root / "reviews" / "daily" / f"trade_date={trade_date}"
    output.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "daily_review/1.0", "trade_date": trade_date,
        "daily_manifest": str(manifest_path) if manifest_path else None,
        "books": books,
        "continuity_policy": "LEGACY_AND_UNIFIED_NAV_MUST_NOT_BE_CHAINED",
    }
    (output / "review.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8",
    )
    rows = "".join(
        "<tr>" + "".join(f"<td>{html.escape(str(value))}</td>" for value in (
            row.get("book_id"), row.get("status"), row.get("config_id"),
            row.get("session_count"), row.get("last_trade_date"),
            (row.get("cutover") or {}).get("status"),
        )) + "</tr>" for row in books
    )
    document = f"""<!doctype html><meta charset='utf-8'><title>Short Alpha Daily Review</title>
<style>body{{font:14px system-ui;margin:32px;color:#17242b}}table{{border-collapse:collapse}}td,th{{border:1px solid #ccd6da;padding:8px}}.warning{{background:#fff2cc;padding:12px}}</style>
<h1>Daily Review · {html.escape(trade_date)}</h1>
<p class='warning'>Cutover 边界：旧正式/候选 Book 与统一组合 Book 的 NAV、持仓和订单不得串联。</p>
<table><thead><tr><th>Book</th><th>状态</th><th>配置</th><th>Session</th><th>最后日期</th><th>Cutover</th></tr></thead><tbody>{rows}</tbody></table>"""
    (output / "index.html").write_text(document, encoding="utf-8")
    return output / "index.html"


def run_review(
    project_root: Path, app: AppConfig, *, run_id: str | None,
    book_id: str | None, open_result: bool,
) -> Path | dict:
    action = app.review.action
    if action == "packet":
        if not run_id:
            raise ValueError("review.action=packet requires --run-id")
        result: Path | dict = build_packet(project_root, run_id, app)
    elif action in {"baseline_compare", "baseline_register"}:
        if not run_id:
            raise ValueError(f"review.action={action} requires --run-id")
        run_dir = _run_dir(project_root, run_id)
        registry = canonical_output_root(project_root) / "reviews" / "baselines.json"
        result = (
            compare_baseline(run_dir, registry, app.review.baseline_name)
            if action == "baseline_compare"
            else register_baseline(run_dir, registry, app.review.baseline_name)
        )
    elif book_id:
        book = canonical_output_root(project_root) / "paper" / book_id
        generate_paper_book_report(book, run_id=book_id)
        result = book / "paper_report.html"
    else:
        result = build_daily_review(project_root, app)
    if open_result and isinstance(result, Path):
        webbrowser.open(result.resolve().as_uri())
    return result


__all__ = ["build_daily_review", "build_packet", "latest_daily_manifest", "run_review"]
