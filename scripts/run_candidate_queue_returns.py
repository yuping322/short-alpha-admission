"""Compute or classify returns for every row in candidate_queue.csv."""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]
QUEUE = PROJECT_ROOT / "resources" / "candidate_queue" / "candidate_queue.csv"
FINA_CACHE = PROJECT_ROOT / "var" / "tushare_research" / "fina_indicator.parquet"


def _run_id() -> str:
    return f"candidate_returns_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"


def _write_report(out: Path, frame: pd.DataFrame, meta: dict) -> None:
    lines = [
        "# Candidate queue — returns summary",
        "",
        f"Generated: `{meta['run_id']}`",
        "",
        "## Status counts",
        "",
        "\n".join(
            f"- {k}: {v}"
            for k, v in frame["return_status"].value_counts().items()
        ),
        "",
        "## All candidates",
        "",
        "| strategy_id | status | total | sharpe | mdd | days | source |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    for _, r in frame.sort_values("strategy_id").iterrows():
        total = r["total_return"]
        total_s = f"{100 * total:.2f}%" if pd.notna(total) else "—"
        sh = r["sharpe"]
        sh_s = f"{sh:.2f}" if pd.notna(sh) else "—"
        mdd = r["max_drawdown"]
        mdd_s = f"{100 * mdd:.2f}%" if pd.notna(mdd) else "—"
        lines.append(
            f"| `{r['strategy_id']}` | {r['return_status']} | {total_s} | {sh_s} | {mdd_s} | {r['n_days']} | {r['data_source']} |"
        )
    lines.extend(["", "## Notes", ""])
    lines.append(
        "- **computed**: daily `net_return` from TuShare snapshot simulation, ETF defense backtest, or macro/factor proxy."
    )
    lines.append(
        "- **card_evidence**: strict replay metrics documented on strategy card (SHADOW sleeves); not re-simulated here."
    )
    lines.append("- **data_blocked**: missing PIT tables (`UNBACKTESTED`); no fabricated returns.")
    lines.append("- **excluded**: stoplist / C-tier; intentionally not run.")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--queue", type=Path, default=QUEUE)
    parser.add_argument("--cross-run", type=Path, required=True)
    parser.add_argument("--cross-snapshot", type=Path, required=True)
    parser.add_argument("--start", default="2019-01-01")
    parser.add_argument("--end", default="2026-12-08")
    parser.add_argument("--output-root", type=Path, default=PROJECT_ROOT / "var" / "candidate_queue")
    args = parser.parse_args()

    token = os.environ.get("TUSHARE_TOKEN", "")
    if not token:
        print("TUSHARE_TOKEN required", file=sys.stderr)
        sys.exit(1)

    sys.path.insert(0, str(PROJECT_ROOT / "extensions" / "src"))
    from short_alpha_admission_extensions.research.candidate_returns import (
        adapt_cross_asset_to_etf_defense,
        evaluate_row,
    )

    run_id = _run_id()
    run_dir = args.output_root / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    etf_snap = run_dir / "etf_defense_snapshot"
    from short_alpha_admission.etf.sources import acquire as acquire_etf_defense

    if not etf_snap.is_dir():
        try:
            acquire_etf_defense(token, "2017-01-01", args.end, etf_snap)
        except (ValueError, OSError):
            adapt_cross_asset_to_etf_defense(args.cross_snapshot, etf_snap)
    elif not (etf_snap / "manifest.json").is_file():
        adapt_cross_asset_to_etf_defense(args.cross_snapshot, etf_snap)

    with args.queue.open(encoding="utf-8") as handle:
        rows = [r for r in csv.DictReader(handle) if r.get("strategy_id", "").strip()]

    results = []
    for row in rows:
        print(f"returns: {row['strategy_id']} ...", flush=True)
        try:
            rr = evaluate_row(
                row,
                project_root=PROJECT_ROOT,
                token=token,
                cross_run=args.cross_run,
                cross_snapshot=args.cross_snapshot,
                etf_defense_snap=etf_snap,
                returns_out=run_dir,
                start=args.start,
                end=args.end,
                fina_cache=FINA_CACHE,
            )
        except Exception as exc:
            from short_alpha_admission_extensions.research.candidate_returns import ReturnRow

            rr = ReturnRow(
                row["strategy_id"],
                row.get("verify_cmd", ""),
                row.get("tier_hint", ""),
                "data_blocked",
                "",
                "",
                None,
                None,
                None,
                None,
                0,
                "error",
                str(exc)[:200],
            )
        results.append(rr.to_dict())

    frame = pd.DataFrame(results)
    frame.to_csv(run_dir / "candidate_returns_summary.csv", index=False)
    meta = {
        "run_id": run_id,
        "n_candidates": len(frame),
        "status_counts": frame["return_status"].value_counts().to_dict(),
        "computed_with_tushare_token": True,
    }
    (run_dir / "manifest.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    docs = PROJECT_ROOT / "docs" / "research" / f"CANDIDATE_RETURNS_{run_id}.md"
    _write_report(docs, frame, meta)
    _write_report(run_dir / "report.md", frame, meta)
    print(json.dumps(meta, indent=2))
    print(f"CSV: {run_dir / 'candidate_returns_summary.csv'}")
    print(f"Report: {docs}")


if __name__ == "__main__":
    main()