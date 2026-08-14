#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

PROJECT = Path(__file__).resolve().parents[1]
from short_alpha_admission.review import metrics
from short_alpha_admission.infrastructure.files import sha256_file


def summarize(run_dir: Path, output_dir: Path, config_path: Path | None = None) -> Path:
    run_dir = run_dir.resolve()
    rows: list[dict] = []
    scenario_files = sorted(run_dir.glob("strategies/*/scenarios/*/daily_strategy_pnl.parquet"))
    if not scenario_files:
        raise FileNotFoundError(f"no scenario daily pnl files: {run_dir}")
    for daily_path in scenario_files:
        daily = pd.read_parquet(daily_path)
        if daily.empty:
            continue
        sid = str(daily_path.parents[2].name)
        scenario_id = str(daily_path.parent.name)
        version = str(daily["strategy_version"].dropna().iloc[0]) if "strategy_version" in daily else ""
        row = {"strategy_id": sid, "strategy_version": version, "scenario_id": scenario_id}
        row.update(metrics(daily["net_return"]))
        for col in ("capital_usage", "turnover"):
            if col in daily:
                row[f"mean_{col}"] = float(pd.to_numeric(daily[col], errors="coerce").mean())
        execution_path = daily_path.parent / "execution_board.parquet"
        if execution_path.exists():
            e = pd.read_parquet(execution_path)
            row.update({
                "signal_count": int(len(e)),
                "tradable_signal_rate": float(e["can_enter"].mean()) if "can_enter" in e else None,
                "mean_fill_ratio": float(pd.to_numeric(e.get("fill_ratio"), errors="coerce").fillna(0).mean()) if "fill_ratio" in e else None,
                "mean_open_gap": float(pd.to_numeric(e.get("open_gap"), errors="coerce").mean()) if "open_gap" in e else None,
                "filled_notional": float(pd.to_numeric(e.get("filled_notional"), errors="coerce").fillna(0).sum()) if "filled_notional" in e else None,
            })
        rows.append(row)
    board = pd.DataFrame(rows).sort_values(["strategy_id", "scenario_id"])
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    board.to_csv(output_dir / "cost_sensitivity_board.csv", index=False)
    payload = {
        "schema_version": "execution_sensitivity/1.0",
        "source_run_dir": str(run_dir),
        "source_run_status": (json.loads((run_dir / "run_status.json").read_text())
                               if (run_dir / "run_status.json").exists() else {"status": "scenario_only"}),
        "source_manifest_sha256": sha256_file(run_dir / "manifest.json") if (run_dir / "manifest.json").exists() else None,
        "config_path": str(config_path.resolve()) if config_path else None,
        "config_sha256": sha256_file(config_path.resolve()) if config_path and config_path.exists() else None,
        "declared_data_snapshot_sha256": (sha256_file(run_dir / "data_declared_snapshot.json")
                                          if (run_dir / "data_declared_snapshot.json").exists() else None),
        "scenario_file_count": len(scenario_files),
        "scenario_artifacts_status": "complete" if len(rows) == len(scenario_files) else "partial",
        "full_runner_postprocess": False,
        "artifacts": {"cost_sensitivity_board.csv": sha256_file(output_dir / "cost_sensitivity_board.csv")},
    }
    (output_dir / "manifest.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    return output_dir


def main() -> int:
    parser = argparse.ArgumentParser(description="Summarize completed execution scenario artifacts without full runner post-processing")
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--config")
    args = parser.parse_args()
    print(summarize(Path(args.run_dir), Path(args.output_dir), Path(args.config) if args.config else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
