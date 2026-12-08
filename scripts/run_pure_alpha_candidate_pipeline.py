"""Batch Tier1–3 screening for Pure Alpha candidate_queue (research-only).

Writes under var/candidate_queue/<run_id>/ and copies summary to docs/research/.
Does not register strategies or mutate registry weights.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]
QUEUE_CSV = PROJECT_ROOT / "resources" / "candidate_queue" / "candidate_queue.csv"
AV2_ROOT = PROJECT_ROOT.parent / "analysis_v2"
FD_SYNTHESIS = (
    AV2_ROOT
    / "scripts/research/factor_discovery/runs"
    / "factor_discovery_20260728_174238_231758"
    / "FINAL_SYNTHESIS.md"
)

STOPLIST_IDS = {
    "quality_cashflow_lowvol_v1",
    "e5c_core",
    "small_cap_fusion_v1",
    "cgo_disposition_v1",
    "emac_conditional_ic_top",
    "bbic_conditional_ic_top",
    "theme_temp_composite",
}

OVERLAP_SKIP_TIER1 = {
    "panic_rebound_v1",
}


@dataclass
class RowResult:
    strategy_id: str
    tier_hint: str
    status: str
    tier1: dict[str, Any] = field(default_factory=dict)
    tier2: dict[str, Any] = field(default_factory=dict)
    tier3: dict[str, Any] = field(default_factory=dict)
    notes: str = ""


def _run_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    return f"candidate_pipeline_{stamp}"


def _load_queue(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    return [row for row in rows if row.get("strategy_id", "").strip()]


def _tier1_stoplist(row: dict[str, str]) -> dict[str, Any]:
    sid = row["strategy_id"]
    if sid in STOPLIST_IDS or row.get("tier_hint") == "C":
        return {"pass": False, "reason": "stoplist_or_C_tier"}
    if sid in OVERLAP_SKIP_TIER1:
        return {"pass": False, "reason": "mechanism_overlap_with_verified_sniper"}
    return {"pass": True, "reason": "ok"}


def _tier1_factor_discovery_static(sid: str) -> dict[str, Any]:
    """Use archived factor_discovery synthesis when live AV2 cache is absent."""
    mapping = {
        "strategy_lottery_limit20_v1": ("limit_up_20d_count", "PASS"),
        "strategy_sue_pead_sparse_v1": ("sue", "CONDITIONAL"),
    }
    if sid not in mapping:
        return {"pass": True, "reason": "no_static_fd_rule", "skipped": True}
    factor, verdict = mapping[sid]
    if not FD_SYNTHESIS.is_file():
        return {"pass": False, "reason": "FINAL_SYNTHESIS.md missing", "factor": factor}
    text = FD_SYNTHESIS.read_text(encoding="utf-8")
    if factor not in text:
        return {"pass": False, "reason": f"{factor} not mentioned in synthesis"}
    passed = verdict in {"PASS", "CONDITIONAL"}
    return {
        "pass": passed,
        "reason": f"archived_fd_{verdict.lower()}",
        "factor": factor,
        "source": str(FD_SYNTHESIS),
    }


def _tier1_event_formula_smoke() -> dict[str, Any]:
    sys.path.insert(0, str(PROJECT_ROOT / "extensions" / "src"))
    from short_alpha_admission_extensions.research import event_formulas as ef

    dates = pd.bdate_range("2025-01-02", periods=40)
    bars = []
    for code in ("sz.000001", "sz.000002"):
        for i, d in enumerate(dates):
            px = 10.0 - 0.05 * i if code.endswith("001") else 12.0
            bars.append({
                "stock_code": code,
                "trade_date": d,
                "open": px * 0.99,
                "close": px,
                "volume": 1_000_000 * (2.0 if i == 35 else 0.5),
            })
    bar_df = pd.DataFrame(bars)
    yang = ef.slow_bleed_first_yang(bar_df)
    fina = pd.DataFrame([{
        "stock_code": "sz.000001",
        "ann_date": pd.Timestamp("2025-03-01"),
        "period": pd.Timestamp("2024-12-31"),
        "net_profit": 1.0,
    }, {
        "stock_code": "sz.000001",
        "ann_date": pd.Timestamp("2024-09-01"),
        "period": pd.Timestamp("2024-06-30"),
        "net_profit": -1.0,
    }, {
        "stock_code": "sz.000001",
        "ann_date": pd.Timestamp("2024-06-01"),
        "period": pd.Timestamp("2024-03-31"),
        "net_profit": -0.5,
    }])
    distress = ef.distress_first_profit(fina)
    return {
        "pass": True,
        "mode": "synthetic",
        "slow_bleed_rows": len(yang),
        "distress_rows": len(distress),
    }


def _tier1_event_formula_tushare(token: str, *, start: str, end: str) -> dict[str, Any]:
    sys.path.insert(0, str(PROJECT_ROOT / "extensions" / "src"))
    from short_alpha_admission_extensions.research import event_formulas as ef
    from short_alpha_admission_extensions.research.tushare_research_fetch import (
        fetch_fina_indicator_net_profit,
        fetch_stock_daily,
    )

    bars = fetch_stock_daily(token, start=start, end=end)
    yang = ef.slow_bleed_first_yang(bars)
    fina = fetch_fina_indicator_net_profit(token, start=start, end=end)
    distress = ef.distress_first_profit(fina) if not fina.empty else pd.DataFrame()
    return {
        "pass": True,
        "mode": "tushare",
        "start": start,
        "end": end,
        "bar_rows": len(bars),
        "symbols": int(bars["stock_code"].nunique()),
        "slow_bleed_rows": len(yang),
        "distress_rows": len(distress),
    }


def _tier1_for_row(row: dict[str, str]) -> dict[str, Any]:
    base = _tier1_stoplist(row)
    if not base["pass"]:
        return base
    sid = row["strategy_id"]
    fd = _tier1_factor_discovery_static(sid)
    if fd.get("skipped") is not True and not fd.get("pass", True):
        return fd
    return {"pass": True, "reason": "tier1_ok", "fd": fd}


def _prepare_gate_panels(snapshot: Path, run_dir: Path) -> tuple[Path | None, Path | None]:
    sys.path.insert(0, str(PROJECT_ROOT / "extensions" / "src"))
    from short_alpha_admission_extensions.research.tushare_research_fetch import write_gate_panels

    panel_dir = run_dir / "gate_panels"
    try:
        engines_path, factors_path = write_gate_panels(snapshot, panel_dir)
        return engines_path, factors_path
    except (FileNotFoundError, ValueError) as exc:
        (panel_dir / "gate_panels_error.json").write_text(
            json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return None, None


def _run_cross_asset(
    run_dir: Path,
    *,
    fetch: bool,
    start: str,
    end: str,
    engines: Path | None,
    factors: Path | None,
    build_gate_panels: bool,
) -> dict[str, Any]:
    snap = run_dir / "cross_asset_snapshot"
    out = run_dir / "cross_asset_run"
    docs = run_dir / "CROSS_ASSET_ROTATION_EXPANSION.md"
    script = PROJECT_ROOT / "scripts" / "research_cross_asset_candidates.py"
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{PROJECT_ROOT / 'src'}:{PROJECT_ROOT / 'extensions' / 'src'}"
    cmd = [
        sys.executable,
        str(script),
        "--snapshot",
        str(snap),
        "--output",
        str(out),
        "--docs",
        str(docs),
        "--start",
        start,
        "--end",
        end,
        "--fetch-start",
        "2017-01-01",
    ]
    if fetch:
        cmd.append("--fetch")
    engines_path = engines
    factors_path = factors
    if build_gate_panels and engines_path is None and factors_path is None and snap.is_dir():
        eng, fac = _prepare_gate_panels(snap, run_dir)
        engines_path, factors_path = eng, fac
    if engines_path and engines_path.is_file():
        cmd.extend(["--engines", str(engines_path)])
    if factors_path and factors_path.is_file():
        cmd.extend(["--factors", str(factors_path)])
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True)
    summary: dict[str, Any] = {
        "exit_code": proc.returncode,
        "stdout_tail": proc.stdout[-4000:] if proc.stdout else "",
        "stderr_tail": proc.stderr[-4000:] if proc.stderr else "",
    }
    if out.is_dir():
        gates = sorted(out.glob("*_gate.json"))
        summary["gate_files"] = [p.name for p in gates]
        for path in gates:
            verdict = json.loads(path.read_text(encoding="utf-8"))
            summary[path.stem] = {
                "verdict": verdict.get("verdict"),
                "gates": {
                    k: v.get("pass") for k, v in verdict.get("gates", {}).items()
                },
            }
    return summary


def _document_unbacktested(run_dir: Path) -> list[dict[str, str]]:
    sys.path.insert(0, str(PROJECT_ROOT / "extensions" / "src"))
    from short_alpha_admission_extensions.research.event_formulas import UNBACKTESTED

    path = run_dir / "unbacktested_blockers.json"
    payload = list(UNBACKTESTED)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload


def _try_av2_discover(run_dir: Path, token: str) -> dict[str, Any]:
    if not AV2_ROOT.is_dir():
        return {"skipped": True, "reason": "analysis_v2 repo not mounted"}
    discover = AV2_ROOT / "scripts/research/factor_discovery/run_fast.py"
    if not discover.is_file():
        return {"skipped": True, "reason": "run_fast.py missing"}
    env = os.environ.copy()
    env["TUSHARE_TOKEN"] = token
    env["ANALYSIS_TUSHARE_TOKEN"] = token
    proc = subprocess.run(
        [sys.executable, str(discover)],
        cwd=str(AV2_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=3600,
    )
    out = {
        "exit_code": proc.returncode,
        "stdout_tail": proc.stdout[-3000:] if proc.stdout else "",
        "stderr_tail": proc.stderr[-3000:] if proc.stderr else "",
    }
    (run_dir / "av2_run_fast.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return out


def _merge_queue_status(
    rows: list[dict[str, str]],
    results: dict[str, RowResult],
    cross_asset: dict[str, Any],
) -> None:
    cross_ids = {
        "etf_rate_duration_rotation_v1",
        "etf_multi_asset_macro_tsmom_v1",
        "sniper_basis_etf_discount_v1",
    }
    for row in rows:
        sid = row["strategy_id"]
        rr = results[sid]
        if not rr.tier1.get("pass", False):
            rr.status = "tier1_fail"
            continue
        if sid in cross_ids:
            key_prefix = sid
            gate_key = next(
                (k for k in cross_asset if k.startswith(key_prefix) and k.endswith("_gate")),
                None,
            )
            if gate_key:
                rr.tier2 = cross_asset[gate_key]
                rr.status = (
                    "tier3_gate_pass"
                    if cross_asset[gate_key].get("verdict") == "PASS"
                    else "tier2_or_gate_fail"
                )
            elif cross_asset.get("exit_code") == 0:
                rr.status = "tier2_done"
            else:
                rr.status = "tier2_fail"
        elif row.get("verify_cmd") == "event_formula_replay":
            rr.status = "tier1_ok_pending_replay"
        elif sid in {"strategy_lottery_limit20_v1", "strategy_sue_pead_sparse_v1"}:
            rr.status = "tier1_ok_av2_strategy_pending"
        elif row.get("tier_hint") == "shadow":
            rr.status = "shadow_baseline"
        else:
            rr.status = "tier1_ok_data_blocked"


def _write_summary_md(
    run_dir: Path,
    run_name: str,
    results: dict[str, RowResult],
    cross_asset: dict[str, Any],
    smoke: dict[str, Any],
    unbacktested: list[dict[str, str]],
) -> Path:
    lines = [
        f"# Pure Alpha candidate pipeline — {run_name}",
        "",
        f"Queue: `{QUEUE_CSV.relative_to(PROJECT_ROOT)}`",
        "",
        "## Tier1 event formula smoke",
        "",
        f"```json\n{json.dumps(smoke, ensure_ascii=False, indent=2)}\n```",
        "",
        "Event bars and income statements default to TuShare (`var/tushare_research/*.parquet` cache).",
        "Cross-asset Gate 3/4 panels are built from the same run's `cross_asset_snapshot` unless `--engines` / `--factors` are passed.",
        "",
        "## Cross-asset Tier2/3",
        "",
        f"exit_code={cross_asset.get('exit_code')}",
        "",
    ]
    for key, val in cross_asset.items():
        if key.endswith("_gate") and isinstance(val, dict):
            lines.append(f"- **{key}**: verdict={val.get('verdict')} gates={val.get('gates')}")
    lines.extend(["", "## Per-candidate status", "", "| strategy_id | tier_hint | status | tier1 |", "|---|---:|---|---|"])
    for rr in sorted(results.values(), key=lambda x: x.strategy_id):
        t1 = rr.tier1.get("reason", "")
        lines.append(f"| `{rr.strategy_id}` | {rr.tier_hint} | {rr.status} | {t1} |")
    lines.extend(["", "## UNBACKTESTED blockers (SAA formulas)", ""])
    for item in unbacktested:
        lines.append(f"- `{item['strategy_id']}`: {item['blocker']}")
    lines.append("")
    dest = run_dir / "summary.md"
    dest.write_text("\n".join(lines), encoding="utf-8")
    docs_dest = PROJECT_ROOT / "docs" / "research" / f"CANDIDATE_PIPELINE_{run_name}.md"
    docs_dest.parent.mkdir(parents=True, exist_ok=True)
    docs_dest.write_text("\n".join(lines), encoding="utf-8")
    return docs_dest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--queue", type=Path, default=QUEUE_CSV)
    parser.add_argument("--output-root", type=Path, default=PROJECT_ROOT / "var" / "candidate_queue")
    parser.add_argument("--fetch-cross-asset", action="store_true", default=True)
    parser.add_argument("--no-fetch-cross-asset", action="store_false", dest="fetch_cross_asset")
    parser.add_argument("--cross-start", default="2019-01-01")
    parser.add_argument("--cross-end", default="2026-12-08")
    parser.add_argument("--engines", type=Path, default=None)
    parser.add_argument("--factors", type=Path, default=None)
    parser.add_argument(
        "--synthetic-smoke",
        action="store_true",
        help="Use toy bars for event-formula smoke instead of Tushare daily",
    )
    parser.add_argument("--formula-start", default="2023-01-01")
    parser.add_argument("--formula-end", default=None)
    parser.add_argument(
        "--build-gate-panels",
        action="store_true",
        default=True,
        help="After cross-asset fetch, build engines/factors CSV from snapshot",
    )
    parser.add_argument("--no-build-gate-panels", action="store_false", dest="build_gate_panels")
    parser.add_argument(
        "--reuse-snapshot",
        type=Path,
        default=None,
        help="Copy an existing cross_asset_snapshot directory instead of re-fetching",
    )
    parser.add_argument("--skip-av2-discover", action="store_true", default=True)
    parser.add_argument("--run-av2-discover", action="store_false", dest="skip_av2_discover")
    args = parser.parse_args()

    token = os.environ.get("TUSHARE_TOKEN", "")
    if args.fetch_cross_asset and not token:
        print("TUSHARE_TOKEN is required for cross-asset fetch", file=sys.stderr)
        sys.exit(1)
    if not args.synthetic_smoke and not token:
        print("TUSHARE_TOKEN is required for real-data event formula pull", file=sys.stderr)
        sys.exit(1)

    formula_end = args.formula_end or datetime.now(timezone.utc).strftime("%Y-%m-%d")

    run_name = _run_id()
    run_dir = args.output_root / run_name
    run_dir.mkdir(parents=True, exist_ok=True)

    rows = _load_queue(args.queue)
    if args.synthetic_smoke:
        smoke = _tier1_event_formula_smoke()
    else:
        print("Pulling Tushare daily/fina for event-formula smoke...", flush=True)
        smoke = _tier1_event_formula_tushare(token, start=args.formula_start, end=formula_end)
    (run_dir / "tier1_formula_smoke.json").write_text(
        json.dumps(smoke, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    results: dict[str, RowResult] = {}
    for row in rows:
        sid = row["strategy_id"]
        t1 = _tier1_for_row(row)
        results[sid] = RowResult(
            strategy_id=sid,
            tier_hint=row.get("tier_hint", ""),
            status="queued",
            tier1=t1,
            notes=row.get("notes", ""),
        )

    cross_asset: dict[str, Any] = {"skipped": True}
    if args.fetch_cross_asset:
        snap = run_dir / "cross_asset_snapshot"
        print("Fetching cross-asset TuShare snapshot...", flush=True)
        sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
        from research_cross_asset_candidates import acquire

        if args.reuse_snapshot and args.reuse_snapshot.is_dir():
            import shutil

            if snap.exists():
                shutil.rmtree(snap)
            shutil.copytree(args.reuse_snapshot, snap)
            print(f"Reused snapshot from {args.reuse_snapshot}", flush=True)
        else:
            acquire(snap, "2017-01-01", args.cross_end)
        print("Scoring cross-asset candidates...", flush=True)
        cross_asset = _run_cross_asset(
            run_dir,
            fetch=False,
            start=args.cross_start,
            end=args.cross_end,
            engines=args.engines,
            factors=args.factors,
            build_gate_panels=args.build_gate_panels,
        )
    (run_dir / "cross_asset_summary.json").write_text(
        json.dumps(cross_asset, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )

    unbacktested = _document_unbacktested(run_dir)
    av2_out: dict[str, Any] = {"skipped": True}
    if not args.skip_av2_discover and token:
        print("Attempting analysis_v2 factor_discovery run_fast...", flush=True)
        try:
            av2_out = _try_av2_discover(run_dir, token)
        except subprocess.TimeoutExpired:
            av2_out = {"exit_code": -1, "reason": "timeout"}
    (run_dir / "av2_discover_summary.json").write_text(
        json.dumps(av2_out, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    _merge_queue_status(rows, results, cross_asset)

    payload = {sid: asdict(rr) for sid, rr in results.items()}
    (run_dir / "candidate_results.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    av2_manifest: str | int | bool | None
    if av2_out.get("skipped"):
        av2_manifest = "skipped"
    else:
        av2_manifest = av2_out.get("exit_code")

    manifest = {
        "run_id": run_name,
        "queue": str(args.queue),
        "cross_asset_exit": cross_asset.get("exit_code"),
        "av2_discover": av2_manifest,
        "n_candidates": len(results),
        "status_counts": pd.Series([r.status for r in results.values()]).value_counts().to_dict(),
    }
    (run_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    docs_path = _write_summary_md(run_dir, run_name, results, cross_asset, smoke, unbacktested)
    cross_run_dir = run_dir / "cross_asset_run"
    cross_snap_dir = run_dir / "cross_asset_snapshot"
    if token and cross_run_dir.is_dir() and cross_snap_dir.is_dir():
        print("Computing per-candidate returns table...", flush=True)
        ret_script = PROJECT_ROOT / "scripts" / "run_candidate_queue_returns.py"
        proc = subprocess.run(
            [
                sys.executable,
                str(ret_script),
                "--cross-run",
                str(cross_run_dir),
                "--cross-snapshot",
                str(cross_snap_dir),
                "--start",
                args.cross_start,
                "--end",
                args.cross_end,
                "--output-root",
                str(args.output_root),
            ],
            env={**os.environ, "PYTHONPATH": f"{PROJECT_ROOT / 'src'}:{PROJECT_ROOT / 'extensions' / 'src'}"},
            capture_output=True,
            text=True,
        )
        returns_manifest = {"exit_code": proc.returncode, "stdout_tail": proc.stdout[-2000:] if proc.stdout else ""}
        if proc.returncode != 0:
            returns_manifest["stderr_tail"] = proc.stderr[-2000:] if proc.stderr else ""
        (run_dir / "candidate_returns_invoke.json").write_text(
            json.dumps(returns_manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    print(f"Summary: {docs_path}")
    print(f"Artifacts: {run_dir}")


if __name__ == "__main__":
    main()