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
    raw = json.loads(Path(passport_path).read_text(encoding="utf-8"))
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
        approved = list(raw.get("approved_presets") or [])
        if not approved:
            errs.append("strategy passport has no approved_presets")
        elif expected_preset is not None and expected_preset not in approved:
            errs.append(
                f"preset {expected_preset!r} not in approved_presets={approved}"
            )

    ref_now = now or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    exp_raw = raw.get("expires_at")
    if exp_raw:
        try:
            exp_dt = datetime.fromisoformat(str(exp_raw).replace("Z", "+00:00"))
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
