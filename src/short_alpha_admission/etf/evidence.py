"""Immutable SAA ETF evidence exports for review and FPE's return reader."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from short_alpha_admission.infrastructure.files import sha256_file

PNL = "standalone_strategy_daily_pnl.parquet"
SPECS = "runtime_specs.json"


def write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def publish(
    output: Path, pnl: pd.DataFrame, specs: dict, source: dict, known_at: str,
) -> None:
    pnl = pnl.copy()
    dates = pd.to_datetime(pnl["trade_date"], errors="raise")
    if (
        pnl.empty or dates.isna().any()
        or dates.dt.tz is not None or not dates.eq(dates.dt.normalize()).all()
        or (dates.dt.date > pd.Timestamp(known_at).date()).any()
        or pnl.duplicated(["strategy_id", "scenario_id", "trade_date"]).any()
        or not np.isfinite(pnl["net_return"]).all() or pnl["net_return"].le(-1).any()
        or pnl[["strategy_id", "strategy_version", "scenario_id"]].isna().any().any()
        or set(pnl["strategy_id"]) != set(specs)
    ):
        raise ValueError("invalid ETF PnL evidence")
    for sid, rows in pnl.groupby("strategy_id"):
        if not rows["strategy_version"].eq(specs[sid]["strategy_version"]).all():
            raise ValueError(f"inconsistent ETF strategy version: {sid}")
    pnl["trade_date"] = dates
    pnl["known_at"] = known_at
    pnl.sort_values(["scenario_id", "strategy_id", "trade_date"]).to_parquet(output / PNL, index=False)
    write_json(output / SPECS, {"schema_version": "runtime_specs/1.0", "specs": specs})
    write_json(output / "manifest.json", {
        "schema_version": "saa_etf_research/1.0",
        "state": "RESEARCH_ONLY", "known_at": known_at, "source": source,
        "sha256": {
            str(path.relative_to(output)): sha256_file(path)
            for path in sorted(output.rglob("*")) if path.is_file()
        },
    })


def import_etf_runs(run_paths: list[Path], output: Path, known_at: str) -> None:
    """Import primary-scenario PnL and original intents without changing their semantics."""
    panels, intents, specs, provenance = [], [], {}, {}
    for root in run_paths:
        manifest_file = root / "manifest.json"
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        if manifest["schema_version"] != "etf_admission_manifest/1.0":
            raise ValueError(f"unsupported ETF source manifest: {root}")
        source_known = pd.Timestamp(manifest["created_at"])
        if source_known.tzinfo is None or source_known > pd.Timestamp(known_at):
            raise ValueError(f"invalid ETF run publication time: {root}")

        def checked(relative: str) -> Path:
            file = root / relative
            if sha256_file(file) != manifest["artifacts"][relative]:
                raise ValueError(f"ETF run artifact hash mismatch: {file}")
            return file

        panel = pd.read_parquet(checked("all_strategy_daily_pnl.parquet"))
        if not panel["schema_version"].eq("daily_portfolio_pnl/1.0").all():
            raise ValueError(f"unsupported ETF DailyPnL: {root}")
        if not panel["run_id"].eq(manifest["run_id"]).all():
            raise ValueError(f"inconsistent ETF run identity: {root}")
        panel = panel.loc[panel["scenario_id"].eq(manifest["primary_scenario"])]
        if panel.empty:
            raise ValueError(f"no primary ETF PnL: {root}")
        for sid, rows in panel.groupby("strategy_id"):
            if sid in specs or not pd.Series([sid]).str.fullmatch(r"[a-zA-Z0-9_\-]+").iloc[0]:
                raise ValueError(f"duplicate or invalid imported ETF strategy: {sid}")
            directory = f"strategies/{sid}"
            runtime = json.loads(checked(f"{directory}/runtime_spec.json").read_text(encoding="utf-8"))
            intent = pd.read_parquet(checked(f"{directory}/target_portfolio_intent.parquet"))
            version = rows["strategy_version"].iloc[0]
            if not (
                intent["strategy_id"].eq(sid).all()
                and intent["strategy_version"].eq(version).all()
                and intent["schema_version"].eq("target_portfolio_intent/1.0").all()
                and intent["run_id"].eq(manifest["run_id"]).all()
            ):
                raise ValueError(f"ETF intent identity disagrees with DailyPnL: {sid}")
            specs[sid] = {
                "strategy_version": version,
                "family_id": runtime.get("family_id"),
                "execution_contract": "target_portfolio_intent/1.0",
                "source_run_id": manifest["run_id"],
                "source_scenario_id": manifest["primary_scenario"],
                "source_manifest_sha256": sha256_file(manifest_file),
                "source_decisions": [
                    row["admission_decision"] for row in manifest.get("decisions", [])
                    if row.get("strategy_id") == sid
                ],
            }
            intents.append(intent)
        panels.append(panel)
        provenance[manifest["run_id"]] = sha256_file(manifest_file)
    output.mkdir(parents=True, exist_ok=False)
    pd.concat(intents, ignore_index=True).to_parquet(output / "source_etf_intents.parquet", index=False)
    publish(output, pd.concat(panels, ignore_index=True), specs, provenance, known_at)
