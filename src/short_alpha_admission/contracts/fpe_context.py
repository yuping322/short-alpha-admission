from __future__ import annotations

"""Export immutable FPE strategy_runtime_context/1.0 snapshots from SAA artifacts."""

from datetime import datetime
import json
import math
from pathlib import Path

from short_alpha_admission.infrastructure.files import atomic_write_text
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
    if valid_until_iso is not None:
        as_of_dt = datetime.fromisoformat(as_of_iso[:-1] + "+00:00" if as_of_iso.endswith("Z") else as_of_iso)
        until_dt = datetime.fromisoformat(valid_until_iso[:-1] + "+00:00" if valid_until_iso.endswith("Z") else valid_until_iso)
        if until_dt < as_of_dt:
            raise ValueError("valid_until must not precede as_of")

    ordered_ids = sorted({str(sid).strip() for sid in strategy_ids if str(sid).strip()})
    if not ordered_ids:
        raise ValueError("strategy_ids must contain at least one strategy_id")

    regime_raw = _load_regime_snapshot(regime_snapshot)
    raw_regime_id = regime_raw.get("regime_id")
    if raw_regime_id is None or not str(raw_regime_id).strip():
        raw_regime_id = regime_raw.get("status")
    regime_id = str(raw_regime_id).strip() if raw_regime_id is not None and str(raw_regime_id).strip() else None
    regime_conf = regime_raw.get("confidence")
    if regime_conf is not None:
        if isinstance(regime_conf, bool):
            raise ValueError(f"regime confidence must be numeric in [0, 1], got {regime_conf!r}")
        regime_conf = float(regime_conf)
        if not math.isfinite(regime_conf) or not (0.0 <= regime_conf <= 1.0):
            raise ValueError(f"regime confidence must be in [0, 1], got {regime_conf}")

    plan = _load_activation_plan(activation_plan)
    activation_map: dict[str, tuple[float, list[str]]] = {}
    if not plan.empty and "strategy_id" not in plan.columns:
        raise ValueError("activation_plan is missing required 'strategy_id' column")
    if not plan.empty:
        if "trade_date" in plan.columns:
            plan = plan.sort_values("trade_date")
        for row in plan.to_dict("records"):
            sid = str(row.get("strategy_id", "")).strip()
            if not sid:
                continue
            enabled_val = row.get("enabled", True)
            if enabled_val is None or (isinstance(enabled_val, float) and math.isnan(enabled_val)):
                raise ValueError(f"activation enabled flag for {sid} is missing/NaN")
            if isinstance(enabled_val, bool):
                enabled = enabled_val
            elif isinstance(enabled_val, str):
                norm_flag = enabled_val.strip().lower()
                if norm_flag in {"true", "1", "yes"}:
                    enabled = True
                elif norm_flag in {"false", "0", "no"}:
                    enabled = False
                else:
                    raise ValueError(f"unsupported activation enabled flag for {sid}: {enabled_val!r}")
            elif isinstance(enabled_val, (int, float)) and enabled_val in (0, 1):
                enabled = bool(enabled_val)
            else:
                raise ValueError(f"unsupported activation enabled flag for {sid}: {enabled_val!r}")

            raw_mult = row.get("weight_multiplier", 1.0)
            if not enabled:
                mult = 0.0
            else:
                if isinstance(raw_mult, bool) or raw_mult is None:
                    raise ValueError(f"activation weight_multiplier for {sid} must be numeric in [0, 1]")
                mult = float(raw_mult)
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
    unknown_deg = sorted(set(str(k).strip() for k in deg_map) - set(ordered_ids))
    if unknown_deg:
        raise ValueError(f"degradation_scores contains unknown strategy_id(s): {unknown_deg}")
    extra_reasons = reason_codes_by_strategy or {}

    strategy_rows: list[dict[str, Any]] = []
    for sid in ordered_ids:
        regime_mult, reasons = activation_map.get(sid, (1.0, []))
        raw_deg = deg_map.get(sid, 0.0)
        if isinstance(raw_deg, bool) or raw_deg is None:
            raise ValueError(f"degradation_score for {sid} must be numeric in [0, 1], got {raw_deg!r}")
        deg_val = float(raw_deg)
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
        atomic_write_text(output_path, yaml.safe_dump(payload, sort_keys=False, allow_unicode=True))

    return payload
