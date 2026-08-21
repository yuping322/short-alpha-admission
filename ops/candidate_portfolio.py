#!/usr/bin/env python3
"""Aggregate immutable ACTIVE candidate shards into one portfolio evidence set."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from short_alpha_admission.artifacts import write_json
from short_alpha_admission.config import load_config
from short_alpha_admission.infrastructure.files import sha256_file


def _frame(path: Path) -> pd.DataFrame:
    return pd.read_parquet(path) if path.exists() else pd.DataFrame()


def _numeric_sum(frame: pd.DataFrame, column: str) -> float:
    if column not in frame:
        return 0.0
    return float(pd.to_numeric(frame[column], errors="coerce").fillna(0).sum())


def build_candidate_portfolio(output_root: Path, book_prefix: str, profile: Path, trade_date: str, *, project_root: Path, destination: Path | None = None) -> Path:
    config = load_config(profile, project_root=project_root)
    active = [allocation for allocation in config.allocations if allocation.participates_in_portfolio]
    destination = destination or output_root.parent / "candidate-portfolio" / f"trade_date={trade_date}"
    staging = destination.with_name(f".{destination.name}.staging")
    if staging.exists():
        # A staging directory is never a valid immutable output.  Preserve it
        # for diagnosis, then allow the deterministic retry to proceed.
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        orphaned = destination.parent / ".orphaned_candidate_portfolio_staging" / f"{staging.name}.{stamp}"
        orphaned.parent.mkdir(parents=True, exist_ok=True)
        staging.replace(orphaned)
    if destination.exists():
        manifest = destination / "manifest.json"
        if manifest.exists():
            try:
                existing = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                existing = {}
            if (existing.get("trade_date") == trade_date and existing.get("book_prefix") == book_prefix
                    and existing.get("status") == "COMPLETE"):
                return destination
            if existing.get("status") == "PARTIAL":
                # A later retry may have all shards available.  Never let an
                # incomplete first attempt permanently poison that date.
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
                archived = destination.parent / ".superseded_candidate_portfolios" / f"{destination.name}.{stamp}"
                archived.parent.mkdir(parents=True, exist_ok=True)
                destination.replace(archived)
            else:
                raise FileExistsError(destination)
        else:
            raise FileExistsError(destination)
    staging.mkdir(parents=True)
    manifests: list[tuple[str, dict]] = []
    fills: list[pd.DataFrame] = []
    holdings: list[pd.DataFrame] = []
    pnls: list[pd.DataFrame] = []
    errors: list[str] = []
    for allocation in active:
        strategy_id = allocation.strategy_id
        allocation_weight = float(allocation.allocation)
        session = output_root / f"{book_prefix}_{strategy_id}" / "sessions" / f"trade_date={trade_date}"
        manifest_path = session / "manifest.json"
        if not manifest_path.exists():
            errors.append(f"{strategy_id}:missing_manifest")
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            errors.append(f"{strategy_id}:invalid_manifest")
            continue
        if manifest.get("status") not in {"COMPLETE", "PARTIAL"}:
            errors.append(f"{strategy_id}:session_{manifest.get('status')}")
        manifests.append((strategy_id, manifest))
        for target, accumulator in (("fills.parquet", fills), ("holdings.parquet", holdings), ("daily_pnl.parquet", pnls)):
            try:
                frame = _frame(session / target)
                if not frame.empty:
                    frame = frame.copy()
                    frame["candidate_strategy_id"] = strategy_id
                    frame["portfolio_allocation"] = allocation_weight
                    if target == "holdings.parquet" and "weight" in frame:
                        frame["sleeve_weight"] = pd.to_numeric(frame["weight"], errors="coerce")
                        frame["portfolio_weight"] = frame["sleeve_weight"] * allocation_weight
                    accumulator.append(frame)
            except Exception as exc:
                errors.append(f"{strategy_id}:invalid_{target}:{type(exc).__name__}")

    release_ids = {str(payload.get("data_release_id", "")) for _, payload in manifests}
    contract_hashes = {str(payload.get("computation_contract_hash", "")) for _, payload in manifests}
    history_starts = {str(payload.get("history_start", ""))[:10] for _, payload in manifests}
    # A shadow-only candidate roster intentionally has no portfolio
    # participants.  Its empty aggregate is valid; contract consistency only
    # applies when at least one active shard contributed a manifest.
    if manifests:
        if len(release_ids) != 1 or "" in release_ids:
            errors.append("inconsistent_data_release_id")
        if len(contract_hashes) != 1 or "" in contract_hashes:
            errors.append("inconsistent_computation_contract_hash")
        if len(history_starts) != 1 or "" in history_starts:
            errors.append("inconsistent_history_start")

    fills_frame = pd.concat(fills, ignore_index=True) if fills else pd.DataFrame()
    holdings_frame = pd.concat(holdings, ignore_index=True) if holdings else pd.DataFrame()
    pnl_frame = pd.concat(pnls, ignore_index=True) if pnls else pd.DataFrame()
    if not pnl_frame.empty:
        contribution = pd.to_numeric(pnl_frame.get("portfolio_contribution"), errors="coerce").fillna(0.0)
        portfolio_pnl = pd.DataFrame([{
            "trade_date": trade_date,
            "net_return": float(contribution.sum()),
            "active_strategy_count": int(pnl_frame.get("strategy_id", pd.Series(dtype=str)).nunique()),
        }])
    else:
        portfolio_pnl = pd.DataFrame([{"trade_date": trade_date, "net_return": 0.0, "active_strategy_count": 0}])
    if not holdings_frame.empty and "stock_code" in holdings_frame:
        aggregate = {"candidate_strategy_id": lambda values: ",".join(sorted(set(values.astype(str))))}
        if "portfolio_weight" in holdings_frame:
            aggregate["weight"] = "sum"
            # Keep the by-strategy artifact at its native sleeve weight.  The
            # combined artifact is the only one whose weight is portfolio
            # scaled; otherwise downstream review could scale it twice.
            combined_source = holdings_frame.assign(weight=holdings_frame["portfolio_weight"])
        elif "weight" in holdings_frame:
            aggregate["weight"] = "sum"
            combined_source = holdings_frame
        else:
            combined_source = holdings_frame
        combined_holdings = combined_source.groupby("stock_code", as_index=False).agg(aggregate)
    else:
        combined_holdings = pd.DataFrame()
    fills_frame.to_parquet(staging / "fills.parquet", index=False)
    holdings_frame.to_parquet(staging / "holdings_by_strategy.parquet", index=False)
    combined_holdings.to_parquet(staging / "holdings.parquet", index=False)
    pnl_frame.to_parquet(staging / "strategy_daily_pnl.parquet", index=False)
    portfolio_pnl.to_parquet(staging / "portfolio_daily_pnl.parquet", index=False)
    execution_summary = pd.DataFrame([{
        "trade_date": trade_date,
        "requested_notional": _numeric_sum(fills_frame, "requested_notional"),
        "filled_notional": _numeric_sum(fills_frame, "filled_notional"),
        "fill_count": int(len(fills_frame)),
        "holding_count": int(len(combined_holdings)),
    }])
    execution_summary.to_csv(staging / "execution_summary.csv", index=False)
    artifact_hashes = {
        path.name: sha256_file(path) for path in sorted(staging.iterdir()) if path.is_file()
    }
    write_json(staging / "manifest.json", {
        "schema_version": "candidate_portfolio/1.0",
        "trade_date": trade_date,
        "book_prefix": book_prefix,
        "active_strategy_ids": [item.strategy_id for item in active],
        "data_release_id": next(iter(release_ids), None),
        "computation_contract_hash": next(iter(contract_hashes), None),
        "history_start": next(iter(history_starts), None),
        "status": "COMPLETE" if not errors else "PARTIAL",
        "errors": errors,
        "artifacts": artifact_hashes,
    })
    staging.replace(destination)
    return destination


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--book-prefix", required=True)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--trade-date", required=True)
    parser.add_argument("--destination", type=Path)
    parser.add_argument("--project-root", type=Path, required=True)
    args = parser.parse_args()
    path = build_candidate_portfolio(args.output_root, args.book_prefix, args.profile, args.trade_date, project_root=args.project_root, destination=args.destination)
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0 if manifest["status"] == "COMPLETE" else 2


if __name__ == "__main__":
    raise SystemExit(main())
