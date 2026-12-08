from __future__ import annotations

"""Export immutable FPE strategy_runtime_context/1.0 snapshots from SAA artifacts."""

from datetime import datetime
import json
import math
from pathlib import Path
from typing import Any, Iterable, Mapping

import pandas as pd
import yaml


def _validate_iso_tz(value: str, field: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{field} must be a non-empty timezone-aware ISO-8601 timestamp")
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        raise ValueError(f"{field} must include a timezone: {value!r}")
    return text


def _load_regime_snapshot(source: Mapping[str, Any] | Path | None) -> dict[str, Any]:
    if source is None:
        return {}
    if isinstance(source, Path):
        return json.loads(source.read_text(encoding="utf-8"))
    return dict(source)


def _load_activation_plan(source: pd.DataFrame | Path | None) -> pd.DataFrame:
    if source is None:
        return pd.DataFrame()
    if isinstance(source, Path):
        return pd.read_csv(source)
    return source.copy()


def export_strategy_runtime_context(
    *,
    strategy_ids: Iterable[str],
    as_of: str,
    known_at: str,
    valid_until: str | None = None,
    regime_snapshot: Mapping[str, Any] | Path | None = None,
    activation_plan: pd.DataFrame | Path | None = None,
    degradation_scores: Mapping[str, float] | None = None,
    reason_codes_by_strategy: Mapping[str, Iterable[str]] | None = None,
    source_id: str = "short_alpha_admission",
    source_version: str = "1.0.0",
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Build (and optionally write) a schema-valid ``strategy_runtime_context/1.0``
    payload consumable by FPE's ``fpe.providers.strategy.runtime_context`` provider.

    Both ``regime_multiplier`` and ``degradation_score`` are strictly bounded to
    ``[0.0, 1.0]`` so FPE can only tighten approved strategy budgets, never raise
    them.  If an ``activation_plan`` is supplied, each strategy's latest
    ``weight_multiplier`` (clamped to ``[0, 1]`` and forced to ``0.0`` when
    ``enabled`` is False) supplies ``regime_multiplier``.
    """
    as_of_iso = _validate_iso_tz(as_of, "as_of")
    known_at_iso = _validate_iso_tz(known_at, "known_at")
    valid_until_iso = _validate_iso_tz(valid_until, "valid_until") if valid_until is not None else None

    ordered_ids = sorted({str(sid).strip() for sid in strategy_ids if str(sid).strip()})
    if not ordered_ids:
        raise ValueError("strategy_ids must contain at least one strategy_id")

    regime_raw = _load_regime_snapshot(regime_snapshot)
    regime_id = regime_raw.get("regime_id") or regime_raw.get("status")
    regime_conf = regime_raw.get("confidence")
    if regime_conf is not None:
        regime_conf = float(regime_conf)
        if not math.isfinite(regime_conf) or not (0.0 <= regime_conf <= 1.0):
            raise ValueError(f"regime confidence must be in [0, 1], got {regime_conf}")

    plan = _load_activation_plan(activation_plan)
    activation_map: dict[str, tuple[float, list[str]]] = {}
    if not plan.empty and "strategy_id" in plan.columns:
        if "trade_date" in plan.columns:
            plan = plan.sort_values("trade_date")
        for row in plan.to_dict("records"):
            sid = str(row.get("strategy_id", "")).strip()
            if not sid:
                continue
            enabled_val = row.get("enabled", True)
            enabled = (
                enabled_val.strip().lower() not in {"false", "0", "no"}
                if isinstance(enabled_val, str)
                else bool(enabled_val)
            )
            raw_mult = row.get("weight_multiplier", 1.0)
            mult = 0.0 if not enabled else float(raw_mult)
            if not math.isfinite(mult) or mult < 0.0 or mult > 1.0:
                raise ValueError(f"activation weight_multiplier for {sid} must be in [0, 1], got {mult}")
            reasons: list[str] = []
            raw_reason = row.get("reason_codes")
            if raw_reason is not None and not pd.isna(raw_reason):
                reasons.extend(code.strip() for code in str(raw_reason).split(";") if code.strip())
            if not enabled:
                reasons.append("ACTIVATION_DISABLED")
            elif mult < 1.0:
                reasons.append("ACTIVATION_REDUCED")
            activation_map[sid] = (mult, reasons)

    deg_map = degradation_scores or {}
    extra_reasons = reason_codes_by_strategy or {}

    strategy_rows: list[dict[str, Any]] = []
    for sid in ordered_ids:
        regime_mult, reasons = activation_map.get(sid, (1.0, []))
        deg_val = float(deg_map.get(sid, 0.0))
        if not math.isfinite(deg_val) or not (0.0 <= deg_val <= 1.0):
            raise ValueError(f"degradation_score for {sid} must be in [0, 1], got {deg_val}")
        combined_reasons = list(reasons)
        if deg_val >= 1.0 - 1e-12:
            combined_reasons.append("DEGRADATION_KILLED")
        elif deg_val > 0.0:
            combined_reasons.append("DEGRADATION_REDUCED")
        for code in extra_reasons.get(sid, ()):
            code_str = str(code).strip()
            if code_str:
                combined_reasons.append(code_str)
        # Deduplicate while preserving order.
        deduped_reasons = list(dict.fromkeys(combined_reasons))
        strategy_rows.append({
            "strategy_id": sid,
            "regime_multiplier": round(regime_mult, 6),
            "degradation_score": round(deg_val, 6),
            "reason_codes": deduped_reasons,
        })

    payload: dict[str, Any] = {
        "schema_version": "strategy_runtime_context/1.0",
        "source_id": str(source_id),
        "source_version": str(source_version),
        "as_of": as_of_iso,
        "known_at": known_at_iso,
    }
    if valid_until_iso is not None:
        payload["valid_until"] = valid_until_iso
    if regime_id is not None or regime_conf is not None:
        market_regime: dict[str, Any] = {}
        if regime_id is not None:
            market_regime["regime_id"] = str(regime_id)
        if regime_conf is not None:
            market_regime["confidence"] = round(regime_conf, 6)
        payload["market_regime"] = market_regime
    payload["strategies"] = strategy_rows

    if output_path is not None:
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(yaml.safe_dump(payload, sort_keys=False, allow_unicode=True), encoding="utf-8")

    return payload
