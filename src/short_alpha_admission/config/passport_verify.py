"""Lightweight zero-dependency verifier for strategy-evaluation passports in SAA."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

STRATEGY_PASSPORT_SCHEMA = "strategy_passport/1.0"
PORTFOLIO_PASSPORT_SCHEMA = "portfolio_passport/1.0"


@dataclass(frozen=True)
class PassportCheckResult:
    valid: bool
    schema_version: str
    verdict: str
    errors: tuple[str, ...]


def verify_admission_passport(
    passport_path: str | Path,
    *,
    expected_preset: str | None = None,
    now: datetime | None = None,
) -> PassportCheckResult:
    """Verify schema, PASS verdict, expiry, and optional preset whitelist without importing SE."""
    try:
        raw = json.loads(Path(passport_path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return PassportCheckResult(
            valid=False,
            schema_version="",
            verdict="",
            errors=(f"failed to load passport JSON: {exc}",),
        )
    if not isinstance(raw, dict):
        return PassportCheckResult(
            valid=False,
            schema_version="",
            verdict="",
            errors=("passport payload must be a JSON object",),
        )
    schema = str(raw.get("schema_version", ""))
    verdict = str(raw.get("verdict", ""))
    errs: list[str] = []

    if schema not in {STRATEGY_PASSPORT_SCHEMA, PORTFOLIO_PASSPORT_SCHEMA}:
        errs.append(f"unsupported passport schema_version={schema!r}")
    if verdict != "PASS":
        errs.append(f"passport verdict={verdict!r} is not PASS")

    if schema == STRATEGY_PASSPORT_SCHEMA:
        if raw.get("mode") != "entrypoint":
            errs.append(f"strategy passport mode={raw.get('mode')!r} must be 'entrypoint'")
        raw_approved = raw.get("approved_presets")
        if not isinstance(raw_approved, list) or not raw_approved:
            errs.append("strategy passport must provide a non-empty list of approved_presets")
        elif any(not isinstance(item, str) or not item.strip() for item in raw_approved):
            errs.append("strategy passport approved_presets must contain non-empty strings")
        elif expected_preset is not None and expected_preset not in raw_approved:
            errs.append(
                f"preset {expected_preset!r} not in approved_presets={raw_approved}"
            )
    elif schema == PORTFOLIO_PASSPORT_SCHEMA and expected_preset is not None:
        raw_approved = raw.get("approved_presets")
        if isinstance(raw_approved, list) and raw_approved:
            if expected_preset not in raw_approved:
                errs.append(f"preset {expected_preset!r} not in portfolio approved_presets={raw_approved}")
        else:
            bound = raw.get("preset") or raw.get("portfolio_id")
            if not isinstance(bound, str) or bound != expected_preset:
                errs.append(f"portfolio passport preset {bound!r} does not match expected_preset={expected_preset!r}")

    ref_now = now or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    exp_raw = raw.get("expires_at")
    if exp_raw is not None and exp_raw != "":
        if not isinstance(exp_raw, str):
            errs.append(f"invalid expires_at timestamp: {exp_raw!r}")
        else:
            try:
                exp_dt = datetime.fromisoformat(exp_raw.replace("Z", "+00:00"))
            except ValueError:
                errs.append(f"invalid expires_at timestamp: {exp_raw!r}")
            else:
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                if exp_dt < ref_now:
                    errs.append(f"passport expired at {exp_raw}")

    return PassportCheckResult(
        valid=len(errs) == 0,
        schema_version=schema,
        verdict=verdict,
        errors=tuple(errs),
    )


def enforce_admission_passport(
    passport_text: str | Path | None,
    *,
    expected_preset: str | None = None,
) -> tuple[bool, dict[str, object]]:
    """Uniform fail-closed passport gate shared by all online SAA entrypoints."""
    if not passport_text:
        if expected_preset is not None and str(expected_preset).strip():
            return False, {
                "status": "BLOCKED",
                "reason": "expected_preset requires a passport path (--passport or SAA_ADMISSION_PASSPORT)",
            }
        return True, {"status": "SKIPPED"}
    passport_path = Path(passport_text).expanduser().resolve()
    if not passport_path.is_file():
        return False, {
            "status": "BLOCKED",
            "reason": f"passport file not found: {passport_path}",
        }
    check = verify_admission_passport(passport_path, expected_preset=expected_preset)
    if not check.valid:
        return False, {
            "status": "BLOCKED",
            "schema_version": check.schema_version,
            "verdict": check.verdict,
            "errors": list(check.errors),
        }
    return True, {
        "status": "PASS",
        "schema_version": check.schema_version,
        "verdict": check.verdict,
        "passport": str(passport_path),
    }


__all__ = [
    "PORTFOLIO_PASSPORT_SCHEMA",
    "STRATEGY_PASSPORT_SCHEMA",
    "PassportCheckResult",
    "enforce_admission_passport",
    "verify_admission_passport",
]
