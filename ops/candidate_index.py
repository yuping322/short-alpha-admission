#!/usr/bin/env python3
"""Build a read-only daily index for the isolated candidate paper books."""
from __future__ import annotations

import argparse
import html
import hashlib
import json
import math
import os
from collections import Counter
from pathlib import Path
from typing import Any

import pandas as pd

PROJECT = Path(__file__).resolve().parents[1]

from short_alpha_admission.config import load_config
from short_alpha_admission.market_data.contracts import contract_for
from short_alpha_admission.paper.evidence import session_evidence_class
from short_alpha_admission.paper.report import generate_paper_session_report
from short_alpha_admission.plugins.registry import resolve_registry


_REPORTER_SESSION_SCHEMAS = {"paper_session/1.2"}


def _reporter_supports(manifest: dict[str, Any]) -> bool:
    schema = _text(manifest.get("schema_version"))
    return schema in _REPORTER_SESSION_SCHEMAS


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


def _fill_ratios(fills: pd.DataFrame, mask: pd.Series | None = None) -> dict[str, float | None]:
    """Return bounded execution coverage plus explicit share/cash ratios.

    ``fill_ratio`` is valued at the pre-slippage model price so it measures how
    much of the requested budget was executable and cannot exceed 100% merely
    because the paper fill price includes adverse slippage.  The actual cash
    ratio remains available separately and is intentionally allowed to exceed
    100% by a small amount.
    """
    # A first T+1 session legitimately has a zero-row fills artifact.  Empty
    # data is not a schema violation and must not become an execution error.
    if fills.empty:
        return {"fill_ratio": None, "share_fill_ratio": None, "notional_fill_ratio": None}
    required = {
        "requested_notional", "filled_notional", "requested_shares",
        "filled_shares", "model_entry_price",
    }
    missing = sorted(required.difference(fills.columns))
    if missing:
        raise ValueError(f"fills artifact missing required columns: {missing}")
    scoped = fills if mask is None else fills.loc[mask]
    requested_notional = pd.to_numeric(
        scoped.get("requested_notional", pd.Series(0.0, index=scoped.index)), errors="coerce"
    ).fillna(0.0)
    filled_notional = pd.to_numeric(
        scoped.get("filled_notional", pd.Series(0.0, index=scoped.index)), errors="coerce"
    ).fillna(0.0)
    requested_shares = pd.to_numeric(
        scoped.get("requested_shares", pd.Series(0.0, index=scoped.index)), errors="coerce"
    )
    filled_shares = pd.to_numeric(
        scoped.get("filled_shares", pd.Series(0.0, index=scoped.index)), errors="coerce"
    ).fillna(0.0)

    model_price = pd.to_numeric(scoped["model_entry_price"], errors="coerce")
    model_filled_notional = (filled_shares * model_price).fillna(0.0)
    model_filled_notional = model_filled_notional.clip(lower=0.0).where(
        model_filled_notional.le(requested_notional), requested_notional
    )
    requested_total = float(requested_notional.sum())
    valid_shares = requested_shares.gt(0)
    requested_share_total = float(requested_shares[valid_shares].sum())
    covered_shares = filled_shares.clip(lower=0.0).where(
        ~valid_shares | filled_shares.le(requested_shares), requested_shares
    )
    return {
        "fill_ratio": _ratio(float(model_filled_notional.sum()), requested_total),
        "share_fill_ratio": _ratio(float(covered_shares[valid_shares].sum()), requested_share_total),
        "notional_fill_ratio": _ratio(float(filled_notional.sum()), requested_total),
    }


def _effective_unit_contract(dataset_id: str, recorded: Any) -> tuple[str, str, bool]:
    """Return current units while preserving a differing immutable record."""
    recorded_text = _text(recorded)
    try:
        effective = contract_for(dataset_id).unit_contract
    except KeyError:
        effective = recorded_text
    return effective, recorded_text, bool(recorded_text and effective != recorded_text)


def _json_ready(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_ready(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_ready(item) for item in value]
    return _clean(value)


def _strategy_metadata(strategy_id: str) -> dict[str, str]:
    """Resolve role/family/mode without making the index depend on one card."""
    try:
        spec = resolve_registry(PROJECT, [strategy_id])[0]
    except Exception:
        return {"role": "Unknown", "family_id": "unknown", "evaluation_mode": "portfolio_candidate"}
    return {
        "role": str(spec.role),
        "family_id": str(spec.metadata.get("family", strategy_id)),
        "evaluation_mode": str(spec.metadata.get("evaluation_mode", "portfolio_candidate")),
    }


def _is_runnable(allocation: object) -> bool:
    return bool(getattr(
        allocation,
        "is_runnable",
        getattr(allocation, "enabled", False)
        and getattr(allocation, "run_state", "ACTIVE") in {"ACTIVE", "SHADOW"},
    ))


def _inventory_row(allocation: object, book_prefix: str, output_root: Path, trade_date: str) -> dict[str, Any]:
    """Expose blocked/rejected definitions without creating fake sessions."""
    strategy_id = str(getattr(allocation, "strategy_id"))
    metadata = _strategy_metadata(strategy_id)
    session = output_root / f"{book_prefix}_{strategy_id}" / "sessions" / f"trade_date={trade_date}"
    unexpected_session = (session / "manifest.json").exists() or (session / "strategy_status.csv").exists()
    return {
        "strategy_id": strategy_id,
        "book_id": f"{book_prefix}_{strategy_id}",
        "run_state": _text(getattr(allocation, "run_state", "INVENTORY_ONLY")),
        "status": "INVENTORY_ONLY",
        "reason": "inventory_only_session_exists" if unexpected_session else "profile_inventory_only_no_daily_compute",
        "session_status": "UNEXPECTED_SESSION" if unexpected_session else "NOT_APPLICABLE",
        "artifact_schema_version": "",
        "evidence_class": "inventory_only",
        "role": metadata["role"], "family_id": metadata["family_id"], "evaluation_mode": metadata["evaluation_mode"],
        "signals": 0, "paper_order_signals": 0, "research_signals": 0,
        "history_signal_count": 0, "current_signal_count": 0, "zero_signal_reason_code": "",
        "planned_orders": 0, "fills": 0, "first_session": False,
        "execution_status": {}, "filled_count": 0, "partial_count": 0, "rejected_count": 0,
        "reject_ratio": None, "lot_too_small": 0, "active_lot_too_small": 0, "shadow_lot_too_small": 0,
        "active_requested_notional": 0.0, "active_filled_notional": 0.0, "active_fill_ratio": None,
        "active_share_fill_ratio": None, "active_notional_fill_ratio": None,
        "fill_ratio": None, "share_fill_ratio": None, "notional_fill_ratio": None,
        "requested_notional": 0.0, "filled_notional": 0.0, "holding_count": 0,
        "capital_usage": None, "sleeve_capital_base_cny": None, "total_capital_base_cny": None,
        "portfolio_allocation": float(getattr(allocation, "allocation", 0.0)),
        "capital_usage_sleeve": None, "capital_usage_total": None,
        "standalone_return": None, "portfolio_contribution": None, "net_return": None,
        "observation_days": 0, "cumulative_return": None, "max_drawdown": None,
        "positive_day_ratio": None, "latest_nav": None,
        "selection_preview": [], "selection_fingerprint": None,
        "data_release_id": "", "computation_contract_hash": "", "report_link": "",
        "errors": ["inventory_only_session_exists"] if unexpected_session else [],
        "data_warning_count": 0, "data_warnings": [], "execution_warning": False,
    }


def _selection_fingerprint(signals: pd.DataFrame) -> str | None:
    if signals.empty or "stock_code" not in signals:
        return None
    columns = [column for column in ["stock_code", "target_weight", "score"] if column in signals]
    ordered = signals[columns].copy().sort_values(columns[0]).fillna("")
    encoded = ordered.to_csv(index=False, float_format="%.12g").encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:20]


def _book_performance(book: Path, strategy_id: str, trade_date: str) -> dict[str, Any]:
    path = book / "paper_daily_pnl.parquet"
    if not path.exists():
        return {
            "observation_days": 0, "cumulative_return": None, "max_drawdown": None,
            "positive_day_ratio": None, "latest_nav": None,
        }
    try:
        frame = pd.read_parquet(path)
    except Exception:
        return {
            "observation_days": 0, "cumulative_return": None, "max_drawdown": None,
            "positive_day_ratio": None, "latest_nav": None,
        }
    if "strategy_id" in frame.columns:
        frame = frame[frame["strategy_id"].astype(str).eq(strategy_id)]
    if "trade_date" in frame.columns:
        dates = pd.to_datetime(frame["trade_date"], errors="coerce")
        frame = frame.loc[dates.le(pd.Timestamp(trade_date))].sort_values("trade_date")
    if frame.empty or "net_return" not in frame.columns:
        return {
            "observation_days": 0, "cumulative_return": None, "max_drawdown": None,
            "positive_day_ratio": None, "latest_nav": None,
        }
    returns = pd.to_numeric(frame["net_return"], errors="coerce").dropna()
    if returns.empty:
        return {
            "observation_days": 0, "cumulative_return": None, "max_drawdown": None,
            "positive_day_ratio": None, "latest_nav": None,
        }
    # Include the capital before the first observation.  Otherwise a first-day
    # loss becomes the baseline and is incorrectly displayed as zero drawdown.
    nav = pd.concat([pd.Series([1.0]), (1.0 + returns).cumprod()], ignore_index=True)
    drawdown = nav / nav.cummax() - 1.0
    return {
        "observation_days": int(len(returns)),
        "cumulative_return": float(nav.iloc[-1] - 1.0),
        "max_drawdown": float(drawdown.min()),
        "positive_day_ratio": float(returns.gt(0).mean()),
        "latest_nav": float(nav.iloc[-1]),
    }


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


def _book_row(
    book: Path,
    strategy_id: str,
    trade_date: str,
    index_dir: Path,
    portfolio_allocation: float,
) -> dict[str, Any]:
    session = book / "sessions" / f"trade_date={trade_date}"
    strategy_id, run_state, status, state = _read_status(session, strategy_id)
    errors = list(state["errors"])
    frames: dict[str, pd.DataFrame] = {}
    for artifact in ("signals", "planned_orders", "fills", "holdings", "research_signals", "research_observations"):
        path = session / f"{artifact}.parquet"
        if path.exists():
            try:
                frames[artifact] = pd.read_parquet(path)
            except Exception as exc:
                frames[artifact] = pd.DataFrame()
                errors.append(f"invalid_{artifact}:{type(exc).__name__}")
        else:
            frames[artifact] = pd.DataFrame()
            if artifact not in {"research_signals", "research_observations"}:
                errors.append(f"missing_{artifact}")
    signals = frames["signals"]
    research_signals = frames["research_signals"]
    planned_orders = frames["planned_orders"]
    fills = frames["fills"]
    holdings = frames["holdings"]
    observation_only = status == "OBSERVATION_ONLY"
    displayed_signals = research_signals if signals.empty and observation_only else signals
    execution = fills.get("execution_status", pd.Series(dtype=str)).fillna("UNKNOWN").astype(str)
    rejects = fills.get("reject_reason", pd.Series(dtype=str)).fillna("").astype(str)
    run_states = fills.get("run_state", pd.Series(dtype=str)).fillna(run_state).astype(str)
    lot = rejects.eq("LOT_TOO_SMALL")
    active = run_states.eq("ACTIVE")
    requested = pd.to_numeric(fills.get("requested_notional", pd.Series(dtype=float)), errors="coerce").fillna(0)
    filled = pd.to_numeric(fills.get("filled_notional", pd.Series(dtype=float)), errors="coerce").fillna(0)
    execution_counts = Counter(execution)
    try:
        fill_ratios = _fill_ratios(fills)
        active_fill_ratios = _fill_ratios(fills, active)
    except ValueError as exc:
        errors.append(f"invalid_fills_schema:{exc}")
        fill_ratios = active_fill_ratios = {
            "fill_ratio": None, "share_fill_ratio": None, "notional_fill_ratio": None,
        }

    ordered_signals = displayed_signals.sort_values("score", ascending=False) if "score" in displayed_signals.columns else displayed_signals
    selection_preview = []
    for _, signal in ordered_signals.head(12).iterrows():
        selection_preview.append({
            "stock_code": _text(signal.get("stock_code")),
            "score": _clean(signal.get("score")),
            "rank_pct": _clean(signal.get("rank_pct")),
            "hold_days": _clean(signal.get("hold_days")),
            "alpha_tag": _text(signal.get("alpha_tag")),
            "beta_tag": _text(signal.get("beta_tag")),
        })

    standalone_return: float | None = None
    portfolio_contribution: float | None = None
    for name in ("daily_pnl.parquet", "portfolio_daily_pnl.parquet"):
        path = session / name
        if not path.exists():
            continue
        try:
            pnl = pd.read_parquet(path)
        except Exception as exc:
            errors.append(f"invalid_{name}:{type(exc).__name__}")
            continue
        if standalone_return is None:
            for column in ("net_return", "portfolio_net_return", "portfolio_return"):
                if column in pnl.columns and not pnl[column].dropna().empty:
                    standalone_return = _clean(pnl[column].dropna().iloc[-1])
                    break
        if portfolio_contribution is None and "portfolio_contribution" in pnl.columns and not pnl["portfolio_contribution"].dropna().empty:
            portfolio_contribution = _clean(pnl["portfolio_contribution"].dropna().iloc[-1])

    report = session / "paper_report.html"
    if not report.exists() and _text(state["manifest"].get("status")) == "COMPLETE" and _reporter_supports(state["manifest"]):
        try:
            generate_paper_session_report(session, run_id=book.name)
        except Exception as exc:
            errors.append(f"report_generation_failed:{type(exc).__name__}")
    report_link = ""
    if report.exists():
        report_link = Path(os.path.relpath(report, start=index_dir)).as_posix()
    elif not report.exists() and _text(state["manifest"].get("status")) == "COMPLETE":
        errors.append("unsupported_report_schema")
    else:
        errors.append("missing_report")
    performance = _book_performance(book, strategy_id, trade_date)
    metadata = _strategy_metadata(strategy_id)
    strategy_row = None
    status_path = session / "strategy_status.csv"
    if status_path.exists():
        try:
            status_frame = pd.read_csv(status_path)
            strategy_row = status_frame.iloc[0].to_dict() if not status_frame.empty else None
        except Exception:
            strategy_row = None
    capital_usage = None
    sleeve_capital_base_cny = None
    if (session / "daily_pnl.parquet").exists():
        try:
            current_pnl = pd.read_parquet(session / "daily_pnl.parquet")
            if "capital_usage" in current_pnl.columns and not current_pnl["capital_usage"].dropna().empty:
                capital_usage = _clean(pd.to_numeric(current_pnl["capital_usage"], errors="coerce").dropna().iloc[-1])
            elif current_pnl.empty:
                capital_usage = 0.0
        except Exception:
            pass
    if "capital_base_cny" in fills.columns and not fills["capital_base_cny"].dropna().empty:
        sleeve_capital_base_cny = _clean(pd.to_numeric(fills["capital_base_cny"], errors="coerce").dropna().iloc[0])
    total_capital_base_cny = _clean((state["manifest"].get("execution_contract") or {}).get("total_capital_base_cny"))
    capital_usage_total = (
        float(capital_usage) * float(portfolio_allocation) if capital_usage is not None else None
    )
    if sleeve_capital_base_cny is None and total_capital_base_cny and portfolio_allocation > 0:
        sleeve_capital_base_cny = float(total_capital_base_cny) * float(portfolio_allocation)
    data_warnings = []
    snapshot_reads = (state["manifest"].get("data_snapshot") or {}).get("reads") or []
    for read in snapshot_reads:
        issues = [str(issue) for issue in (read.get("issues") or [])]
        if _text(read.get("status")).upper() == "WARN" or issues:
            dataset_id = _text(read.get("dataset_id"), "unknown")
            effective_units, recorded_units, corrected = _effective_unit_contract(
                dataset_id, read.get("unit_contract")
            )
            data_warnings.append({
                "dataset_id": dataset_id,
                "status": _text(read.get("status"), "WARN"),
                "issues": issues,
                "unit_contract": effective_units,
                "recorded_unit_contract": recorded_units if corrected else "",
                "unit_contract_corrected": corrected,
            })
    return {
        "strategy_id": strategy_id,
        "book_id": book.name,
        "run_state": run_state,
        "status": status,
        "reason": state["reason"],
        "session_status": _text(state["manifest"].get("status"), "MISSING"),
        "artifact_schema_version": _text(state["manifest"].get("schema_version")),
        "evidence_class": session_evidence_class(session),
        "role": metadata["role"],
        "family_id": metadata["family_id"],
        "evaluation_mode": metadata["evaluation_mode"],
        "signals": int(len(displayed_signals)),
        "paper_order_signals": int(len(signals)),
        "research_signals": int(len(research_signals)),
        "history_signal_count": int(_clean((strategy_row or {}).get("history_signal_count")) or 0),
        "current_signal_count": int(_clean((strategy_row or {}).get("current_signal_count")) or 0),
        "zero_signal_reason_code": _text((strategy_row or {}).get("zero_signal_reason_code")),
        "planned_orders": int(len(planned_orders)),
        "fills": int(len(fills)),
        "first_session": state["manifest"].get("previous_session") in (None, "", {}),
        "execution_status": dict(execution_counts),
        "filled_count": int(execution_counts.get("FILLED", 0)),
        "partial_count": int(execution_counts.get("PARTIAL", 0)),
        "rejected_count": int(execution_counts.get("REJECTED", 0)),
        "reject_ratio": _ratio(float(execution_counts.get("REJECTED", 0)), float(len(fills))),
        "lot_too_small": int(lot.sum()),
        "active_lot_too_small": int((lot & active).sum()),
        "shadow_lot_too_small": int((lot & ~active).sum()),
        "active_requested_notional": float(requested[active].sum()),
        "active_filled_notional": float(filled[active].sum()),
        "active_fill_ratio": active_fill_ratios["fill_ratio"],
        "active_share_fill_ratio": active_fill_ratios["share_fill_ratio"],
        "active_notional_fill_ratio": active_fill_ratios["notional_fill_ratio"],
        **fill_ratios,
        "requested_notional": float(requested.sum()),
        "filled_notional": float(filled.sum()),
        "holding_count": int(len(holdings)),
        "capital_usage": capital_usage,
        "sleeve_capital_base_cny": sleeve_capital_base_cny,
        "total_capital_base_cny": total_capital_base_cny,
        "portfolio_allocation": portfolio_allocation,
        "capital_usage_sleeve": capital_usage,
        "capital_usage_total": capital_usage_total,
        "standalone_return": standalone_return,
        "portfolio_contribution": portfolio_contribution,
        # The dashboard's net return is the standalone sleeve return; it must
        # not be compared to allocated portfolio contribution.
        "net_return": standalone_return,
        **performance,
        "selection_preview": selection_preview,
        "selection_fingerprint": _selection_fingerprint(displayed_signals),
        "data_release_id": _text(state["manifest"].get("data_release_id")),
        "computation_contract_hash": _text(state["manifest"].get("computation_contract_hash")),
        "report_link": report_link,
        "errors": sorted(set(errors)),
        "data_warning_count": len(data_warnings),
        "data_warnings": data_warnings,
        "execution_warning": bool(errors) or int(execution_counts.get("REJECTED", 0)) > 0 or int(lot.sum()) > 0,
    }


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def _family_summary(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        family = _text(row.get("family_id"), "unknown")
        item = grouped.setdefault(family, {
            "family_id": family, "strategy_count": 0, "signals": 0,
            "return_observations": 0, "positive_returns": 0,
            "negative_returns": 0, "warnings": 0, "duplicate_strategies": 0,
        })
        item["strategy_count"] += 1
        item["signals"] += int(row.get("signals") or 0)
        item["return_observations"] += int(row.get("net_return") is not None)
        item["positive_returns"] += int(row.get("net_return") is not None and row.get("net_return") > 0)
        item["negative_returns"] += int(row.get("net_return") is not None and row.get("net_return") < 0)
        item["warnings"] += int(row.get("data_warning_count") or 0)
        item["duplicate_strategies"] += int(row.get("is_duplicate_selection", False))
    return sorted(grouped.values(), key=lambda item: (-item["signals"], item["family_id"]))


def _candidate_portfolio_summary(output_root: Path, trade_date: str) -> dict[str, Any]:
    root = output_root.parent / "candidate-portfolio"
    points: list[dict[str, Any]] = []
    for directory in sorted(root.glob("trade_date=*")):
        if not directory.is_dir():
            continue
        day = directory.name.removeprefix("trade_date=")
        if day > trade_date:
            continue
        path = directory / "portfolio_daily_pnl.parquet"
        if not path.exists():
            continue
        try:
            frame = pd.read_parquet(path)
        except Exception:
            continue
        if frame.empty or "net_return" not in frame:
            continue
        value = float(pd.to_numeric(frame["net_return"], errors="coerce").fillna(0).sum())
        points.append({"trade_date": day, "net_return": value})
    if not points:
        return {"status": "data_missing", "points": [], "latest_nav": None, "cumulative_return": None, "max_drawdown": None}
    nav = 1.0
    peak = 1.0
    for point in points:
        nav *= 1.0 + point["net_return"]
        peak = max(peak, nav)
        point["nav"] = nav
        point["drawdown"] = nav / peak - 1.0
    active_count = None
    current = root / f"trade_date={trade_date}" / "portfolio_daily_pnl.parquet"
    if current.exists():
        try:
            current_frame = pd.read_parquet(current)
            active_count = int(pd.to_numeric(current_frame.get("active_strategy_count", pd.Series(dtype=float)), errors="coerce").max())
        except Exception:
            pass
    return {
        "status": "ok", "points": points, "latest_nav": nav,
        "cumulative_return": nav - 1.0, "max_drawdown": min(point["drawdown"] for point in points),
        "active_strategy_count": active_count,
    }


def _previous_delta(index_root: Path, trade_date: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    previous_dates = sorted(
        p.name.removeprefix("trade_date=")
        for p in index_root.glob("trade_date=*")
        if p.is_dir() and p.name.removeprefix("trade_date=") < trade_date and (p / "index.json").exists()
    )
    if not previous_dates:
        return {"status": "no_previous_day", "previous_trade_date": None, "status_changes": [], "signal_changes": 0, "return_changes": 0}
    previous_path = index_root / f"trade_date={previous_dates[-1]}" / "index.json"
    try:
        previous = json.loads(previous_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"status": "previous_unreadable", "previous_trade_date": previous_dates[-1], "status_changes": [], "signal_changes": 0, "return_changes": 0}
    old = {str(row.get("strategy_id")): row for row in previous.get("rows", [])}
    changes = []
    signal_changes = 0
    return_changes = 0
    for row in rows:
        sid = str(row.get("strategy_id"))
        prior = old.get(sid)
        if not prior:
            changes.append({"strategy_id": sid, "change": "NEW"})
            continue
        if prior.get("status") != row.get("status"):
            changes.append({"strategy_id": sid, "change": f'{prior.get("status", "—")} → {row.get("status", "—")}'})
        signal_changes += int((row.get("signals") or 0) != (prior.get("signals") or 0))
        if row.get("net_return") != prior.get("net_return"):
            return_changes += 1
    return {
        "status": "ok", "previous_trade_date": previous_dates[-1],
        "status_changes": changes[:40], "signal_changes": signal_changes, "return_changes": return_changes,
    }


def _inline_line_chart(points: list[dict[str, Any]], title: str, key: str = "nav") -> str:
    values = [point.get(key) for point in points if point.get(key) is not None]
    if not values:
        return f'<div class="empty-chart">{html.escape(title)}：暂无 ACTIVE 候选组合收益观测</div>'
    width, height, pad = 760, 210, 32
    low, high = min(values), max(values)
    if low == high:
        low, high = low - 1e-9, high + 1e-9
    coords = []
    for index, point in enumerate(points):
        x = pad + (width - 2 * pad) * index / max(len(points) - 1, 1)
        y = height - pad - (height - 2 * pad) * (float(point[key]) - low) / (high - low)
        coords.append(f"{x:.1f},{y:.1f}")
    return f'<div class="candidate-history"><div class="chart-caption">{html.escape(title)}<span>{html.escape(points[0]["trade_date"])} → {html.escape(points[-1]["trade_date"])}</span></div><svg viewBox="0 0 {width} {height}" role="img" aria-label="{html.escape(title)}"><line class="history-axis" x1="{pad}" y1="{height-pad}" x2="{width-pad}" y2="{height-pad}"/><polyline class="history-line" points="{" ".join(coords)}"/><text class="history-label" x="{pad}" y="16">{_percent(high, 3)}</text><text class="history-label" x="{pad}" y="{height-4}">{_percent(low, 3)}</text></svg></div>'


def _build_dashboard_document(payload: dict[str, Any]) -> str:
    trade_date = str(payload["trade_date"])
    summary = payload["summary"]
    rows = payload["rows"]
    cards = [
        ("候选策略", _number(summary["strategy_count"]), "本页比较的独立候选账本"),
        ("完整 session", f'{summary["session_status_counts"].get("COMPLETE", 0)}/{summary["strategy_count"]}', "manifest status=COMPLETE"),
        ("非空选股策略", f'{summary["strategies_with_signals"]}/{summary["strategy_count"]}', "当日 signals > 0"),
        ("可交易候选信号", _number(summary["paper_order_signals"]), "会进入 planned_orders 的组合候选信号"),
        ("研究观察信号", _number(summary["research_signals"]), "仅作因子/零权重观察，不产生订单"),
        ("T+1 计划单", _number(summary["planned_orders"]), "本日新生成，下一交易日结算"),
        ("昨日计划结算", _number(summary["fills"]), "本日 fills 终态记录"),
        ("正收益策略", _number(summary["positive_return_strategies"]), f'{summary["return_observation_strategies"]} 个策略已有收益观测'),
        ("负收益策略", _number(summary["negative_return_strategies"]), "独立策略当日净收益小于 0"),
        ("HTML 报告", f'{summary["reports"]}/{summary["strategy_count"]}', "每策略完整审计报告"),
        ("硬错误", _number(summary["error_count"]), "仅缺失或不可读产物；不含执行/PIT 警告"),
        ("执行警告策略", _number(summary["execution_warning"]), "存在拒单、不足一手或产物错误"),
        ("数据口径警告", f'{summary["data_warning_strategies"]}/{summary["runnable_strategy_count"]}',
         f'{summary["data_warning_events"]} 条 PIT、来源或单位 caveat；{summary["unit_contract_corrections"]} 条旧单位记录已校正展示'),
    ]
    card_html = "".join(
        f'<article class="kpi"><div class="kpi-label">{html.escape(label)}</div><div class="kpi-value">{html.escape(value)}</div><div class="kpi-note">{html.escape(note)}</div></article>'
        for label, value, note in cards
    )
    has_return_observations = summary["return_observation_strategies"] > 0
    default_chart_metric = "net_return" if has_return_observations else "signals"
    default_sort = "net_return:desc" if has_return_observations else "signals:desc"
    server_rendered_rows = []
    for row in sorted(rows, key=lambda item: (item.get("net_return") is not None, item.get("net_return") or -math.inf), reverse=True):
        preview = "、".join(item["stock_code"] for item in row.get("selection_preview", [])[:4]) or "—"
        report = f'<a href="{html.escape(row["report_link"], quote=True)}">详细报告</a>' if row["report_link"] else "—"
        server_rendered_rows.append("<tr>" + "".join([
            f'<td>{html.escape(row["strategy_id"])}</td>',
            f'<td>{html.escape(row["run_state"])} / {html.escape(row["status"])}</td>',
            f'<td>{_percent(row["net_return"], 4)}</td>',
            f'<td>{_percent(row["cumulative_return"], 4)}</td>',
            f'<td>{_percent(row["max_drawdown"], 4)}</td>',
            f'<td>{row["observation_days"]:,}</td>',
            f'<td>{row["signals"]:,}</td>',
            f'<td>{html.escape(preview)}</td>',
            f'<td>{row["planned_orders"]:,}</td>',
            f'<td>{row["fills"]:,}</td>',
            f'<td>{_percent(row["fill_ratio"], 1)}</td>',
            f'<td>{_percent(row["notional_fill_ratio"], 1)}</td>',
            f'<td>{_percent(row["reject_ratio"], 1)}</td>',
            f'<td>{_percent(row["capital_usage_sleeve"], 1)}</td>',
            f'<td>{_percent(row["capital_usage_total"], 1)}</td>',
            f'<td>{row["holding_count"]:,}</td>',
            f'<td>{row["data_warning_count"]:,} / {"是" if row["execution_warning"] else "否"}</td>',
            f'<td>{report}</td>',
        ]) + "</tr>")
    rows_json = json.dumps(_json_ready(rows), ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    rows_json = rows_json.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    first_session_note = (
        f'本批 {summary["strategy_count"]} 个账本均为首个 session：本日计划单在下一交易日结算，因此 fills / PnL 为 0 是预期结果。'
        if summary["first_sessions"] == summary["runnable_strategy_count"] and summary["fills"] == 0
        else "收益、fills 与当日信号不是同一批数据：fills 结算上一 session 的计划单；signals / planned T+1 是本日新选股。"
    )
    if payload.get("topology_errors"):
        first_session_note += " 候选盘拓扑错误：检测到合并账本；候选盘必须按策略使用独立 FORWARD book。"
    family_rows = payload.get("family_summary", [])
    family_table = "".join(
        f'<tr><td>{html.escape(str(item["family_id"]))}</td><td>{item["strategy_count"]:,}</td><td>{item["signals"]:,}</td><td>{item["return_observations"]:,}</td><td>{item["positive_returns"]:,}</td><td>{item["negative_returns"]:,}</td><td>{item["duplicate_strategies"]:,}</td><td>{item["warnings"]:,}</td></tr>'
        for item in family_rows
    ) or '<tr><td colspan="8">暂无家族信息</td></tr>'
    funnel = payload.get("evidence_funnel", {})
    funnel_html = "".join(
        f'<div class="funnel-item"><b>{int(funnel.get(key, 0)):,}</b><span>{html.escape(label)}</span></div>'
        for key, label in [
            ("configured", "配置策略"), ("runnable", "可运行"), ("complete", "已完成"),
            ("observed", "已观察"), ("executed", "可执行"), ("return_observed", "有收益观测"),
        ]
    )
    delta = payload.get("previous_delta", {})
    delta_rows = "".join(
        f'<tr><td>{html.escape(str(item["strategy_id"]))}</td><td>{html.escape(str(item["change"]))}</td></tr>'
        for item in delta.get("status_changes", [])
    ) or '<tr><td colspan="2">无状态变化</td></tr>'
    duplicate_rows = "".join(
        f'<tr><td>{index + 1}</td><td>{html.escape("、".join(group))}</td><td>{len(group):,}</td></tr>'
        for index, group in enumerate(payload.get("duplicate_groups", []))
    ) or '<tr><td colspan="3">当前没有重复选股组</td></tr>'
    portfolio = payload.get("candidate_portfolio", {})
    portfolio_html = _inline_line_chart(portfolio.get("points", []), "ACTIVE 候选组合净值")
    insight_html = f'''<section class="insights"><section class="insight-panel"><h2>候选证据漏斗</h2><p>状态与收益口径分层显示；收益观测不足时不把统计指标当作晋级结论。</p><div class="funnel">{funnel_html}</div><p>上一交易日：{html.escape(str(delta.get("previous_trade_date") or "—"))} · 状态变化 {len(delta.get("status_changes", [])):,} · 信号变化策略 {int(delta.get("signal_changes", 0)):,} · 收益变化策略 {int(delta.get("return_changes", 0)):,}</p></section><section class="insight-panel"><h2>ACTIVE 候选组合</h2><p>只聚合 profile 中参与组合的 ACTIVE 分片，不能与 standalone 策略横向收益相加。</p>{portfolio_html}<p>累计收益 {_percent(portfolio.get("cumulative_return"), 3)} · 最大回撤 {_percent(portfolio.get("max_drawdown"), 3)} · 当前 ACTIVE 数 {portfolio.get("active_strategy_count", "—")}</p></section></section><section class="insights"><section class="insight-panel"><h2>策略家族分布</h2><p>用于识别家族集中、重复研究和 warnings 聚集。</p><div class="table-wrap"><table><thead><tr><th>家族</th><th>策略</th><th>信号</th><th>收益观测</th><th>正收益</th><th>负收益</th><th>重复选股</th><th>警告</th></tr></thead><tbody>{family_table}</tbody></table></div></section><section class="insight-panel"><h2>重复选股组</h2><p>selection fingerprint 相同的策略组；重复不代表收益独立。</p><div class="table-wrap"><table><thead><tr><th>组</th><th>策略</th><th>数量</th></tr></thead><tbody>{duplicate_rows}</tbody></table></div></section></section><section class="insight-panel"><h2>上一交易日状态变化</h2><p>仅比较同一候选 index 的 as-of 页面，不跨越缺失日期。</p><div class="table-wrap"><table><thead><tr><th>策略</th><th>变化</th></tr></thead><tbody>{delta_rows}</tbody></table></div></section>'''
    document = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>候选盘策略比较 · __TRADE_DATE__</title>
<style>
:root{--ink:#14252c;--muted:#65767d;--paper:#f3f6f7;--panel:#fff;--line:#d7e0e3;--teal:#176b87;--green:#28784d;--red:#b13d3d;--amber:#a76b17;--navy:#162a33}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}a{color:var(--teal)}
.top{background:var(--navy);color:#fff;padding:18px 28px}.top-inner{max-width:1800px;margin:auto;display:flex;justify-content:space-between;align-items:end;gap:20px}.eyebrow{color:#9dc9d4;font-size:11px;font-weight:800;letter-spacing:.12em}.top h1{font-size:27px;margin:3px 0}.top p{margin:0;color:#c5d3d6}.fresh{font-size:12px;color:#c5d3d6;text-align:right}
main{max-width:1800px;margin:auto;padding:18px 28px 56px}.notice{background:#edf6f8;border:1px solid #bdd8df;border-left:4px solid var(--teal);border-radius:7px;padding:11px 14px}.notice strong{display:block;margin-bottom:3px}.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin:16px 0}.kpi{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:12px}.kpi-label{font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.04em}.kpi-value{font-size:23px;font-weight:800;margin:3px 0}.kpi-note{font-size:11px;color:var(--muted)}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:9px;margin-top:14px}.panel-head{padding:14px 16px;border-bottom:1px solid var(--line);display:flex;align-items:end;justify-content:space-between;gap:12px}.panel-head h2{margin:0;font-size:17px}.panel-head p{margin:2px 0 0;color:var(--muted);font-size:12px}.chart-controls,.filters{display:flex;flex-wrap:wrap;gap:8px;align-items:end}.field{display:flex;flex-direction:column;gap:3px}.field label{font-size:10px;color:var(--muted);font-weight:700;text-transform:uppercase}.field input,.field select{min-height:36px;border:1px solid var(--line);border-radius:6px;padding:7px 9px;background:#fff;color:var(--ink);font:inherit}.field input{min-width:240px}.filters{padding:12px 16px;border-bottom:1px solid var(--line);position:sticky;top:0;z-index:8;background:rgba(255,255,255,.96);backdrop-filter:blur(8px)}
.chart{padding:10px 14px;max-height:660px;overflow:auto}.bar-row{display:grid;grid-template-columns:minmax(170px,260px) 1fr 86px;gap:10px;align-items:center;min-height:28px}.bar-label{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;background:none;border:0;color:var(--teal);text-align:left;padding:0;cursor:pointer;font:12px/1.2 inherit}.bar-track{height:15px;background:#edf1f2;border-radius:3px;position:relative;overflow:hidden}.bar-track.signed:after{content:"";position:absolute;left:50%;top:0;bottom:0;width:1px;background:#9aabb0}.bar{position:absolute;top:2px;bottom:2px;min-width:1px;border-radius:2px;background:var(--teal)}.bar.pos{background:var(--green)}.bar.neg{background:var(--red)}.bar-value{text-align:right;font-variant-numeric:tabular-nums;font-size:11px}.empty-chart{padding:40px;text-align:center;color:var(--muted)}
.detail{padding:14px 16px}.detail[hidden]{display:none}.detail-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:8px}.mini{background:#f6f9f9;border:1px solid #e2e8ea;border-radius:6px;padding:9px}.mini b{display:block;font-size:16px}.mini span{font-size:10px;color:var(--muted)}.picks{display:flex;flex-wrap:wrap;gap:5px;margin-top:10px}.pick{background:#eaf2f4;color:#225a69;border-radius:4px;padding:4px 7px;font:12px ui-monospace,SFMono-Regular,Menlo,monospace}.detail-actions{display:flex;gap:10px;margin-top:12px}
 .results{color:var(--muted);font-size:12px}.table-wrap{overflow:auto;max-height:760px}table{border-collapse:collapse;width:100%;font-size:12px}th{position:sticky;top:61px;z-index:5;background:#eef3f4;color:#53666d;text-align:left}th button{border:0;background:none;color:inherit;font:inherit;font-weight:700;cursor:pointer;padding:0}td,th{padding:8px 9px;border-bottom:1px solid #e7edef;white-space:nowrap}tbody tr:hover{background:#f3f9fa}.strategy-button{border:0;background:none;color:var(--teal);font-weight:700;cursor:pointer;padding:0;text-align:left}.badge{display:inline-block;padding:2px 6px;border-radius:10px;font-size:10px;font-weight:700}.ACTIVE,.READY,.COMPLETE{background:#dcecdf;color:var(--green)}.SHADOW,.PARTIAL{background:#e4eef2;color:var(--teal)}.REJECTED,.ERROR_BLOCKED,.FAILED{background:#f3dddd;color:var(--red)}.NOT_RUN{background:#f4ead2;color:var(--amber)}.ret-pos{color:var(--green);font-weight:700}.ret-neg{color:var(--red);font-weight:700}.preview{max-width:260px;overflow:hidden;text-overflow:ellipsis}.method{color:var(--muted);font-size:12px;margin:12px 2px}.method code{font-size:11px}
.insights{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}.insight-panel{background:var(--panel);border:1px solid var(--line);border-radius:9px;margin-top:14px;padding:14px 16px}.insight-panel h2{font-size:17px;margin:0 0 3px}.insight-panel p{color:var(--muted);font-size:12px;margin:3px 0 10px}.funnel{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}.funnel-item{background:#eef5f6;padding:10px;text-align:center}.funnel-item b{display:block;font-size:20px;color:var(--teal)}.funnel-item span{font-size:11px;color:var(--muted)}.candidate-history{overflow:auto}.chart-caption{display:flex;justify-content:space-between;color:var(--muted);font-size:12px;margin-bottom:5px}.chart-caption span{font-size:11px}.candidate-history svg{display:block;width:100%;min-width:620px;background:#fbfcfc}.history-axis{stroke:#dfe7e9}.history-line{fill:none;stroke:var(--teal);stroke-width:3;stroke-linecap:round;stroke-linejoin:round}.history-label{fill:#65767d;font-size:11px}
@media(max-width:800px){.insights{grid-template-columns:1fr}}
@media(max-width:800px){.top{padding:16px}.top-inner{display:block}.fresh{text-align:left;margin-top:8px}main{padding:12px}.panel-head{display:block}.chart-controls{margin-top:8px}.field input{min-width:180px}.bar-row{grid-template-columns:130px 1fr 70px}.kpis{grid-template-columns:repeat(2,1fr)}th{top:113px}}
</style></head><body>
<header class="top"><div class="top-inner"><div><div class="eyebrow">SHORT ALPHA · CANDIDATE PAPER</div><h1>候选策略横向比较</h1><p>__RUNNABLE_COUNT__ 本可运行独立账本，另含库存记录；保留每策略详细审计报告。</p></div><div class="fresh">交易日 __TRADE_DATE__<br>证据粒度：strategy × trade_date</div></div></header>
<main><div class="notice"><strong>阅读口径</strong>__NOTICE__ 候选收益均为单策略 standalone paper 收益，不能直接相加，也不代表正式组合收益。</div>
<section class="kpis">__CARDS__</section>
<section class="panel"><div class="panel-head"><div><h2>全策略比较图</h2><p id="chart-subtitle">图中始终列出当前筛选范围内的全部策略；尚无该指标的策略显示为“—”。</p></div><div class="chart-controls"><div class="field"><label for="chart-metric">比较指标</label><select id="chart-metric"><option value="net_return" __RETURN_SELECTED__>当日净收益</option><option value="cumulative_return">累计净收益</option><option value="max_drawdown">最大回撤</option><option value="signals" __SIGNALS_SELECTED__>当日信号数</option><option value="fill_ratio">预算成交率（模型价）</option><option value="notional_fill_ratio">实际成交金额/预算</option><option value="capital_usage_sleeve">独立账本资金使用率</option><option value="capital_usage_total">总组合资金使用率</option></select></div></div></div><div id="chart" class="chart" aria-live="polite"></div></section>
__INSIGHTS__
<section class="panel"><div class="panel-head"><div><h2>策略筛选与排名</h2><p>搜索、筛选、排序会同时作用于比较图和明细表。</p></div><span id="result-count" class="results"></span></div>
<div class="filters"><div class="field"><label for="search">策略/选股代码</label><input id="search" type="search" placeholder="例如 small_cap 或 sz.002372"></div><div class="field"><label for="run-state">运行状态</label><select id="run-state"><option value="">全部</option><option>ACTIVE</option><option>SHADOW</option><option>ERROR_BLOCKED</option><option>REJECTED</option></select></div><div class="field"><label for="status">结果状态</label><select id="status"><option value="">全部</option><option>READY</option><option>NO_SIGNAL</option><option>OBSERVATION_ONLY</option><option>INVENTORY_ONLY</option><option>NOT_RUN</option><option>DATA_BLOCKED</option><option>FAILED</option></select></div><div class="field"><label for="signal-filter">选股结果</label><select id="signal-filter"><option value="">全部</option><option value="nonzero">有信号</option><option value="zero">零信号</option></select></div><div class="field"><label for="return-filter">当日收益</label><select id="return-filter"><option value="">全部</option><option value="positive">正收益</option><option value="negative">负收益</option><option value="zero">零收益</option><option value="missing">尚无收益</option></select></div><div class="field"><label for="sort">默认排序</label><select id="sort"><option value="net_return:desc" __RETURN_SORT_SELECTED__>独立收益 高→低</option><option value="cumulative_return:desc">累计独立收益 高→低</option><option value="max_drawdown:desc">回撤 小→大</option><option value="signals:desc" __SIGNALS_SORT_SELECTED__>信号数 多→少</option><option value="fill_ratio:desc">预算成交率 高→低</option><option value="notional_fill_ratio:desc">实际金额/预算 高→低</option><option value="capital_usage_total:desc">总组合资金使用 高→低</option><option value="strategy_id:asc">策略名 A→Z</option></select></div></div>
<div id="strategy-detail" class="detail" hidden></div>
<div class="table-wrap"><table><thead><tr><th><button data-sort="strategy_id">策略</button></th><th><button data-sort="run_state">状态</button></th><th><button data-sort="net_return">当日收益</button></th><th><button data-sort="cumulative_return">累计收益</button></th><th><button data-sort="max_drawdown">最大回撤</button></th><th><button data-sort="observation_days">收益天数</button></th><th><button data-sort="signals">信号</button></th><th>Top 选股</th><th><button data-sort="planned_orders">T+1</button></th><th><button data-sort="fills">结算</button></th><th><button data-sort="fill_ratio">预算成交率</button></th><th><button data-sort="notional_fill_ratio">实际金额/预算</button></th><th><button data-sort="reject_ratio">拒绝率</button></th><th><button data-sort="capital_usage_sleeve">账本资金</button></th><th><button data-sort="capital_usage_total">组合资金</button></th><th><button data-sort="holding_count">持仓</button></th><th>数据/执行警告</th><th>报告</th></tr></thead><tbody id="strategy-rows">__FALLBACK_ROWS__</tbody></table></div></section>
<p class="method">单位：收益、回撤、成交率、拒绝率与资金使用率在 JSON 中均为 decimal ratio，页面统一乘 100 显示百分数；requested/filled notional 为人民币元，股数与条数为 count。预算成交率按模型价估值并限制在 100% 内；实际金额/预算使用含滑点成交价，可能略高于 100%。独立账本资金使用率以策略 sleeve 为分母；总组合资金使用率等于独立账本使用率 × 配置中的 ACTIVE allocation，SHADOW allocation 为 0。数据来源：<code>candidate-state/paper/&lt;book&gt;/sessions/trade_date=__TRADE_DATE__</code> 与各账本的 <code>paper_daily_pnl.parquet</code>。累计收益按日净收益复利；最大回撤基于该独立账本净值序列。页面只读、无外部网络依赖。</p></main>
<script>
const ROWS=__ROWS_JSON__;
const $=id=>document.getElementById(id);const escapeHtml=value=>String(value??"").replace(/[&<>"']/g,ch=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[ch]));
const fmtNum=(v,d=0)=>v==null?"—":Number(v).toLocaleString("zh-CN",{minimumFractionDigits:d,maximumFractionDigits:d});
const fmtPct=(v,d=2)=>v==null?"—":`${(Number(v)*100).toFixed(d)}%`;const retClass=v=>v>0?"ret-pos":v<0?"ret-neg":"";
let sortKey="__DEFAULT_SORT_KEY__",sortDir=-1,currentDetail=null;
const metricMeta={net_return:{label:"当日独立收益",fmt:v=>fmtPct(v,4),signed:true},cumulative_return:{label:"累计独立收益",fmt:v=>fmtPct(v,4),signed:true},max_drawdown:{label:"最大回撤",fmt:v=>fmtPct(v,4),signed:true},signals:{label:"当日信号数",fmt:v=>fmtNum(v),signed:false},fill_ratio:{label:"预算成交率（模型价）",fmt:v=>fmtPct(v,1),signed:false},notional_fill_ratio:{label:"实际成交金额/预算",fmt:v=>fmtPct(v,1),signed:false},capital_usage_sleeve:{label:"独立账本资金使用率",fmt:v=>fmtPct(v,1),signed:false},capital_usage_total:{label:"总组合资金使用率",fmt:v=>fmtPct(v,1),signed:false}};
function selectedRows(){const q=$("search").value.trim().toLowerCase(),state=$("run-state").value,status=$("status").value,sig=$("signal-filter").value,ret=$("return-filter").value;return ROWS.filter(r=>{const picks=(r.selection_preview||[]).map(x=>x.stock_code).join(" ").toLowerCase();if(q&&!r.strategy_id.toLowerCase().includes(q)&&!picks.includes(q))return false;if(state&&r.run_state!==state)return false;if(status&&r.status!==status)return false;if(sig==="nonzero"&&r.signals<=0)return false;if(sig==="zero"&&r.signals!==0)return false;if(ret==="positive"&&!(r.net_return>0))return false;if(ret==="negative"&&!(r.net_return<0))return false;if(ret==="zero"&&r.net_return!==0)return false;if(ret==="missing"&&r.net_return!=null)return false;return true})}
function compare(a,b,key,dir){const av=a[key],bv=b[key];if(av==null&&bv==null)return a.strategy_id.localeCompare(b.strategy_id);if(av==null)return 1;if(bv==null)return-1;if(typeof av==="string")return dir*av.localeCompare(bv);return dir*(av-bv)}
function badge(value){return `<span class="badge ${escapeHtml(value)}">${escapeHtml(value)}</span>`}
function renderTable(){const data=selectedRows().sort((a,b)=>compare(a,b,sortKey,sortDir));$("result-count").textContent=`显示 ${data.length} / ${ROWS.length} 个策略`;$("strategy-rows").innerHTML=data.map(r=>{const picks=(r.selection_preview||[]).slice(0,4).map(x=>x.stock_code).join("、")||"—",warnings=`${fmtNum(r.data_warning_count)} / ${r.execution_warning?'是':'否'}`;return `<tr><td><button class="strategy-button" data-detail="${escapeHtml(r.strategy_id)}">${escapeHtml(r.strategy_id)}</button></td><td>${badge(r.run_state)} ${badge(r.status)}</td><td class="${retClass(r.net_return)}">${fmtPct(r.net_return,4)}</td><td class="${retClass(r.cumulative_return)}">${fmtPct(r.cumulative_return,4)}</td><td class="${retClass(r.max_drawdown)}">${fmtPct(r.max_drawdown,4)}</td><td>${fmtNum(r.observation_days)}</td><td>${fmtNum(r.signals)}</td><td class="preview" title="${escapeHtml(picks)}">${escapeHtml(picks)}</td><td>${fmtNum(r.planned_orders)}</td><td>${fmtNum(r.fills)}</td><td>${fmtPct(r.fill_ratio,1)}</td><td>${fmtPct(r.notional_fill_ratio,1)}</td><td>${fmtPct(r.reject_ratio,1)}</td><td>${fmtPct(r.capital_usage_sleeve,1)}</td><td>${fmtPct(r.capital_usage_total,1)}</td><td>${fmtNum(r.holding_count)}</td><td>${warnings}</td><td>${r.report_link?`<a href="${escapeHtml(r.report_link)}">完整 HTML</a>`:"—"}</td></tr>`}).join("");if(currentDetail&&!data.some(r=>r.strategy_id===currentDetail))hideDetail();renderChart(data)}
function renderChart(data=selectedRows()){const key=$("chart-metric").value,meta=metricMeta[key],values=[...data].sort((a,b)=>compare(a,b,key,-1)),numeric=values.filter(r=>r[key]!=null);$("chart-subtitle").textContent=`${meta.label} · ${values.length} 个策略，其中 ${numeric.length} 个有数值`;if(!values.length){$("chart").innerHTML='<div class="empty-chart">当前筛选条件下没有策略</div>';return}const maxAbs=Math.max(...numeric.map(r=>Math.abs(Number(r[key]))),1e-12);$("chart").innerHTML=values.map(r=>{const missing=r[key]==null,value=missing?0:Number(r[key]),size=missing?0:Math.max(Math.abs(value)/maxAbs*(meta.signed?50:100),.25),position=meta.signed?(value>=0?`left:50%;width:${size}%`:`right:50%;width:${size}%`):`left:0;width:${size}%`;return `<div class="bar-row"><button class="bar-label" data-detail="${escapeHtml(r.strategy_id)}" title="${escapeHtml(r.strategy_id)}">${escapeHtml(r.strategy_id)}</button><div class="bar-track ${meta.signed?'signed':''}">${missing?'':`<span class="bar ${value>0?'pos':value<0?'neg':''}" style="${position}"></span>`}</div><span class="bar-value ${retClass(meta.signed?value:0)}">${missing?'—':meta.fmt(value)}</span></div>`}).join("")}
function showDetail(id){const r=ROWS.find(x=>x.strategy_id===id);if(!r)return;currentDetail=id;const picks=(r.selection_preview||[]).map(x=>`<span class="pick" title="score ${x.score==null?'—':Number(x.score).toFixed(4)}">${escapeHtml(x.stock_code)}</span>`).join("")||'<span class="results">本日零信号</span>',warningRows=(r.data_warnings||[]).map(w=>`<li><code>${escapeHtml(w.dataset_id)}</code> · ${escapeHtml((w.issues||[]).join('; ')||w.status)}${w.unit_contract?` · 生效单位：${escapeHtml(w.unit_contract)}`:''}${w.recorded_unit_contract?` · manifest 旧记录（仅审计保留）：${escapeHtml(w.recorded_unit_contract)}`:''}</li>`).join('')||'<li>无数据口径警告</li>';$("strategy-detail").innerHTML=`<div class="panel-head"><div><h2>${escapeHtml(r.strategy_id)}</h2><p>${badge(r.run_state)} ${badge(r.status)} · ${escapeHtml(r.evidence_class)} ${r.reason?`· ${escapeHtml(r.reason)}`:''}</p></div><button id="close-detail" type="button">关闭</button></div><div class="detail-grid"><div class="mini"><b class="${retClass(r.net_return)}">${fmtPct(r.net_return,4)}</b><span>当日净收益</span></div><div class="mini"><b class="${retClass(r.cumulative_return)}">${fmtPct(r.cumulative_return,4)}</b><span>累计净收益</span></div><div class="mini"><b>${fmtPct(r.max_drawdown,4)}</b><span>最大回撤</span></div><div class="mini"><b>${fmtNum(r.signals)}</b><span>当日信号</span></div><div class="mini"><b>${fmtPct(r.fill_ratio,1)}</b><span>预算成交率（模型价）</span></div><div class="mini"><b>${fmtPct(r.share_fill_ratio,1)}</b><span>股数成交率</span></div><div class="mini"><b>${fmtPct(r.notional_fill_ratio,1)}</b><span>实际成交金额/预算</span></div><div class="mini"><b>${fmtNum(r.holding_count)}</b><span>当前持仓</span></div><div class="mini"><b>${fmtPct(r.capital_usage_sleeve,1)}</b><span>独立账本资金使用率</span></div><div class="mini"><b>${fmtPct(r.capital_usage_total,1)}</b><span>总组合资金使用率</span></div><div class="mini"><b>${fmtNum(r.observation_days)}</b><span>收益观测日</span></div><div class="mini"><b>${r.execution_warning?'是':'否'}</b><span>执行警告</span></div></div><h3>数据口径警告</h3><ul>${warningRows}</ul><h3>Top 选股预览</h3><div class="picks">${picks}</div><div class="detail-actions">${r.report_link?`<a href="${escapeHtml(r.report_link)}">打开完整单策略报告 →</a>`:''}</div>`;$("strategy-detail").hidden=false;$("close-detail").onclick=hideDetail;$("strategy-detail").scrollIntoView({behavior:"smooth",block:"nearest"})}
function hideDetail(){currentDetail=null;$("strategy-detail").hidden=true}
document.querySelectorAll(".filters input,.filters select").forEach(el=>el.addEventListener("input",()=>{if(el.id==="sort"){const [key,direction]=el.value.split(":");sortKey=key;sortDir=direction==="asc"?1:-1}renderTable()}));$("chart-metric").addEventListener("change",()=>renderChart());document.addEventListener("click",event=>{const target=event.target.closest("[data-detail]");if(target)showDetail(target.dataset.detail);const header=event.target.closest("[data-sort]");if(header){const key=header.dataset.sort;sortDir=sortKey===key?-sortDir:-1;sortKey=key;$("sort").value=`${key}:${sortDir===1?'asc':'desc'}`;renderTable()}});renderTable();
</script></body></html>"""
    return (document
            .replace("__TRADE_DATE__", html.escape(trade_date))
            .replace("__RUNNABLE_COUNT__", _number(summary["runnable_strategy_count"]))
            .replace("__NOTICE__", html.escape(first_session_note))
            .replace("__CARDS__", card_html)
            .replace("__FALLBACK_ROWS__", "".join(server_rendered_rows))
            .replace("__RETURN_SELECTED__", "selected" if default_chart_metric == "net_return" else "")
            .replace("__SIGNALS_SELECTED__", "selected" if default_chart_metric == "signals" else "")
            .replace("__RETURN_SORT_SELECTED__", "selected" if default_sort.startswith("net_return") else "")
            .replace("__SIGNALS_SORT_SELECTED__", "selected" if default_sort.startswith("signals") else "")
            .replace("__DEFAULT_SORT_KEY__", default_sort.split(":", 1)[0])
            .replace("__ROWS_JSON__", rows_json)
            .replace("__INSIGHTS__", insight_html))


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
    allocations = [item for item in load_config(profile, project_root=PROJECT).allocations if item.enabled]
    runnable_allocations = [item for item in allocations if _is_runnable(item)]
    inventory_allocations = [item for item in allocations if not _is_runnable(item)]
    expected = [item.strategy_id for item in runnable_allocations]
    known_inventory = {item.strategy_id for item in allocations}
    books = {name: output_root / f"{book_prefix}_{name}" for name in expected}
    portfolio_allocations = {
        item.strategy_id: (
            float(getattr(item, "allocation", 0.0))
            if getattr(item, "run_state", "ACTIVE") == "ACTIVE" else 0.0
        )
        for item in runnable_allocations
    }
    unregistered_books: set[str] = set()
    topology_errors: list[str] = []
    combined_book = output_root / book_prefix
    if combined_book.is_dir() and (combined_book / "sessions").is_dir():
        # Candidate books are one immutable shard per strategy.  A manually
        # consolidated rehearsal book can still be inspected directly, but it
        # must never be mixed into the candidate index as if it were a shard.
        topology_errors.append(f"combined_book_not_allowed:{combined_book}")
    for book in output_root.glob(f"{book_prefix}_*"):
        strategy_id = book.name.removeprefix(f"{book_prefix}_")
        candidate_session = book / "sessions" / f"trade_date={trade_date}"
        candidate_status = candidate_session / "strategy_status.csv"
        if candidate_status.is_file():
            try:
                status_rows = pd.read_csv(candidate_status)
            except (OSError, ValueError):
                status_rows = pd.DataFrame()
            if len(status_rows) > 1:
                topology_errors.append(
                    f"combined_book_not_allowed:{book}:strategy_rows={len(status_rows)}"
                )
                continue
        # A prior daily run may still have a directory for an entry that has
        # since become inventory-only.  Do not revive it as an executable row.
        if book.is_dir() and strategy_id not in known_inventory:
            books[strategy_id] = book
            unregistered_books.add(strategy_id)
    rows = [
        _book_row(
            books[name], name, trade_date, index_root / f"trade_date={trade_date}",
            portfolio_allocations.get(name, 0.0),
        )
        for name in sorted(books)
    ]
    for row in rows:
        if row["strategy_id"] in unregistered_books:
            row["errors"] = sorted(set(row["errors"] + ["unregistered_book"]))
    rows.extend(_inventory_row(item, book_prefix, output_root, trade_date) for item in inventory_allocations)
    for row in rows:
        row["execution_warning"] = bool(row["errors"]) or row["rejected_count"] > 0 or row["lot_too_small"] > 0
        row["duplicate_selection_group"] = []
        row["is_duplicate_selection"] = False
    fingerprint_groups: dict[str, list[str]] = {}
    for row in rows:
        fingerprint = row.get("selection_fingerprint")
        if fingerprint:
            fingerprint_groups.setdefault(str(fingerprint), []).append(str(row["strategy_id"]))
    for fingerprint, strategy_ids in fingerprint_groups.items():
        if len(strategy_ids) > 1:
            for row in rows:
                if row.get("selection_fingerprint") == fingerprint:
                    row["duplicate_selection_group"] = sorted(strategy_ids)
                    row["is_duplicate_selection"] = True
    summary = {
        "strategy_count": len(rows),
        "runnable_strategy_count": len(runnable_allocations),
        "inventory_strategy_count": len(inventory_allocations),
        "session_status_counts": dict(Counter(row["session_status"] for row in rows)),
        "evidence_class_counts": dict(Counter(row["evidence_class"] for row in rows)),
        "run_state_counts": dict(Counter(row["run_state"] for row in rows)),
        "status_counts": dict(Counter(row["status"] for row in rows)),
        "signals": sum(row["signals"] for row in rows),
        "paper_order_signals": sum(row["paper_order_signals"] for row in rows),
        "research_signals": sum(row["research_signals"] for row in rows),
        "strategies_with_signals": sum(row["signals"] > 0 for row in rows),
        "planned_orders": sum(row["planned_orders"] for row in rows),
        "fills": sum(row["fills"] for row in rows),
        "first_sessions": sum(row["first_session"] for row in rows),
        "lot_too_small": sum(row["lot_too_small"] for row in rows),
        "active_lot_too_small": sum(row["active_lot_too_small"] for row in rows),
        "reports": sum(bool(row["report_link"]) for row in rows),
        "positive_return_strategies": sum(row["net_return"] is not None and row["net_return"] > 0 for row in rows),
        "negative_return_strategies": sum(row["net_return"] is not None and row["net_return"] < 0 for row in rows),
        "return_observation_strategies": sum(row["net_return"] is not None for row in rows),
        "error_count": sum(bool(row["errors"]) for row in rows) + len(topology_errors),
        # Session completion is an artifact-commit marker, not a strategy
        # success signal. These fields make the distinction visible.
        "artifact_committed": sum(row["session_status"] == "COMPLETE" for row in rows),
        "strategy_executed": sum(row["status"] in {"READY", "NO_SIGNAL"} for row in rows),
        "strategy_observed": sum(row["status"] in {"READY", "NO_SIGNAL", "OBSERVATION_ONLY"} for row in rows),
        "current_signal_ready": sum(row["status"] == "READY" for row in rows),
        "no_signal": sum(row["status"] == "NO_SIGNAL" for row in rows),
        "observation_only": sum(row["status"] == "OBSERVATION_ONLY" for row in rows),
        "inventory_only": sum(row["status"] == "INVENTORY_ONLY" for row in rows),
        "not_run": sum(row["status"] == "NOT_RUN" for row in rows),
        "data_blocked": sum(row["status"] == "DATA_BLOCKED" for row in rows),
        "failed": sum(row["status"] == "FAILED" for row in rows),
        "execution_warning": sum(bool(row["execution_warning"]) for row in rows),
        "data_warning_strategies": sum(row["data_warning_count"] > 0 for row in rows),
        "data_warning_events": sum(row["data_warning_count"] for row in rows),
        "unit_contract_corrections": sum(
            warning.get("unit_contract_corrected", False)
            for row in rows
            for warning in row["data_warnings"]
        ),
        "duplicate_selection_groups": sum(len(strategy_ids) > 1 for strategy_ids in fingerprint_groups.values()),
        "duplicate_selection_strategies": sum(len(strategy_ids) for strategy_ids in fingerprint_groups.values() if len(strategy_ids) > 1),
        "topology_error_count": len(topology_errors),
    }
    payload = {
        "schema_version": "candidate_index/2.1", "trade_date": trade_date, "book_prefix": book_prefix,
        "summary": summary, "rows": rows,
        "family_summary": _family_summary(rows),
        "duplicate_groups": [sorted(strategy_ids) for strategy_ids in fingerprint_groups.values() if len(strategy_ids) > 1],
        "evidence_funnel": {
            "configured": len(rows), "runnable": len(runnable_allocations),
            "complete": sum(row["session_status"] == "COMPLETE" for row in rows),
            "observed": summary["strategy_observed"], "executed": summary["strategy_executed"],
            "return_observed": summary["return_observation_strategies"],
        },
        "candidate_portfolio": _candidate_portfolio_summary(output_root, trade_date),
        "previous_delta": _previous_delta(index_root, trade_date, rows),
        "topology_errors": topology_errors,
    }
    daily_dir = index_root / f"trade_date={trade_date}"
    _write(daily_dir / "index.json", json.dumps(_json_ready(payload), ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    if refresh_reports:
        for _, book in sorted(books.items()):
            session = book / "sessions" / f"trade_date={trade_date}"
            row = next((row for row in rows if row["book_id"] == book.name), None)
            if row and _text(row["session_status"]) == "COMPLETE" and _reporter_supports({"schema_version": row.get("artifact_schema_version")}):
                try:
                    generate_paper_session_report(session, run_id=book.name)
                except Exception as exc:
                    row["errors"] = sorted(set(row["errors"] + [f"report_generation_failed:{type(exc).__name__}"]))
        summary["error_count"] = sum(bool(row["errors"]) for row in rows) + len(topology_errors)
        for row in rows:
            row["execution_warning"] = bool(row["errors"]) or row["rejected_count"] > 0 or row["lot_too_small"] > 0
        summary["execution_warning"] = sum(bool(row["execution_warning"]) for row in rows)
        _write(daily_dir / "index.json", json.dumps(_json_ready(payload), ensure_ascii=False, indent=2, allow_nan=False) + "\n")

    _write(daily_dir / "index.html", _build_dashboard_document(payload))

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
