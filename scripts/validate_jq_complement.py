#!/usr/bin/env python3
"""Build every jq_complement_v1 sleeve on a local Tushare release and check contracts."""

from __future__ import annotations

import argparse
import json
import traceback
from pathlib import Path

from short_alpha_admission.config.card_loader import load_card
from short_alpha_admission.contracts.signals import validate_signals
from short_alpha_admission.data.pit import validate_known_at
from short_alpha_admission.plugins.configs import run_config
from short_alpha_admission.plugins.registry import build_registry
from short_alpha_admission_extensions.data_sources.local_tushare import LocalTushareProvider


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("/tmp/tushare-jq-release"))
    parser.add_argument("--project", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--start", default="2024-03-01")
    parser.add_argument("--end", default="2026-12-09")
    parser.add_argument("--output", type=Path, default=Path("/tmp/jq-complement-validation.json"))
    args = parser.parse_args()

    provider = LocalTushareProvider(args.root)
    registry = build_registry(args.project)
    cfg = run_config("jq_complement_v1", project_root=args.project)
    ids = [a.strategy_id for a in cfg.allocations]
    report: dict[str, object] = {"preset_ids": ids, "strategies": {}, "bugs": []}

    for strategy_id in ids:
        spec = registry[strategy_id]
        entry: dict[str, object] = {"status": "ok"}
        try:
            load_card(spec.card_path)
        except Exception as exc:
            report["bugs"].append(f"{strategy_id}: card load failed: {exc}")
            entry["status"] = "card_error"
            report["strategies"][strategy_id] = entry
            continue
        try:
            signals, daily = spec.builder(args.project, args.start, args.end, data_provider=provider)
        except Exception:
            report["bugs"].append(f"{strategy_id}: builder raised")
            entry["status"] = "build_error"
            entry["traceback"] = traceback.format_exc()
            report["strategies"][strategy_id] = entry
            continue
        entry["signals"] = int(len(signals))
        entry["signal_dates"] = int(signals["signal_date"].nunique()) if not signals.empty else 0
        entry["daily_rows"] = int(len(daily))
        if signals.empty:
            report["bugs"].append(f"{strategy_id}: empty signals")
            entry["status"] = "empty"
        else:
            try:
                validate_signals(signals)
            except Exception as exc:
                report["bugs"].append(f"{strategy_id}: validate_signals: {exc}")
                entry["status"] = "invalid_signals"
            pit = validate_known_at(signals)
            if not pit.empty:
                report["bugs"].append(f"{strategy_id}: known_at violations {len(pit)}")
            key_cols = [c for c in ("strategy_id", "strategy_version", "signal_date", "stock_code") if c in signals.columns]
            if signals.duplicated(key_cols, keep=False).any():
                report["bugs"].append(f"{strategy_id}: duplicate signal keys")
            sums = signals.groupby("signal_date")["target_weight"].sum()
            if ((sums - 1.0).abs() > 1e-4).any():
                report["bugs"].append(f"{strategy_id}: weights do not sum to 1 on some dates")
        report["strategies"][strategy_id] = entry
        print(strategy_id, entry.get("status"), entry.get("signals"), flush=True)

    args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("bugs", len(report["bugs"]), flush=True)
    for line in report["bugs"]:
        print(" -", line, flush=True)
    if report["bugs"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()