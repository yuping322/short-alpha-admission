"""Independent verifier for strategy-evaluation passports in SAA."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

STRATEGY_PASSPORT_SCHEMA = "strategy_passport/1.0"
PORTFOLIO_PASSPORT_SCHEMA = "portfolio_passport/1.0"


_PRESET_METRICS = (
    "fill_ratio_50w", "fill_ratio_100w", "excess_cagr_2x", "ann_turnover_1way",
    "nw_alpha_ann", "nw_tstat", "pbo_cscv", "dsr", "max_corr",
    "delta_sharpe_full", "delta_mdd_full", "delta_sharpe_fpe",
)


def _weights_sha256(path: Path) -> str:
    """Match the strategy_passport/1.0 canonical row digest without importing SE."""
    import pandas as pd

    frame = pd.read_parquet(path)
    if frame.empty:
        return hashlib.sha256(b"EMPTY").hexdigest()
    for column, aliases in (
        ("date", ("signal_date", "trade_date")),
        ("symbol", ("stock_code", "ts_code")),
        ("weight", ("target_weight",)),
    ):
        if column not in frame:
            for alias in aliases:
                if alias in frame:
                    frame[column] = frame[alias]
                    break
    rows = frame[["date", "symbol", "weight"]].copy()
    dates = rows["date"].astype("string").str.strip().str.replace(r"^(\d{8})\.0$", r"\1", regex=True)
    dates = dates.str.replace(r"(?:[Zz]|[+-]\d{2}:?\d{2})$", "", regex=True)
    rows["date"] = pd.to_datetime(dates, format="mixed").dt.strftime("%Y-%m-%d")
    rows["symbol"] = (
        rows["symbol"].astype(str).str.strip().str.upper()
        .str.replace(r"^(SH|SZ|BJ)\.(\d+)$", r"\2.\1", regex=True)
    )
    rows["weight"] = pd.to_numeric(rows["weight"], errors="raise").round(8)
    rows = rows.sort_values(["date", "symbol", "weight"])
    digest = hashlib.sha256()
    for date, symbol, raw in rows.itertuples(index=False, name=None):
        weight = 0.0 if abs(float(raw)) < 1e-12 else float(raw)
        digest.update(f"{date}|{symbol}|{weight:.8f}\n".encode())
    return digest.hexdigest()


def _verify_preset_evidence(directory: Path, info: dict[str, Any]) -> None:
    reasons = info.get("reasons")
    if reasons is not None and (not isinstance(reasons, list) or reasons):
        raise ValueError("PASS preset contains invalid reasons")
    for key in _PRESET_METRICS:
        if key in info:
            value = info[key]
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError(f"invalid {key}")
    base = directory.resolve()
    for kind in ("weights", "returns"):
        raw, expected = info.get(f"{kind}_path"), info.get(f"{kind}_sha256")
        if kind == "returns" and raw is None and expected is None:
            continue
        if not isinstance(raw, str) or not raw.strip() or not isinstance(expected, str) or not expected.strip():
            raise ValueError(f"missing or invalid {kind}_path/{kind}_sha256")
        path = (base / raw.strip()).resolve()
        if not path.is_relative_to(base) or not path.is_file():
            raise ValueError(f"invalid or missing {kind}_path")
        actual = _weights_sha256(path) if kind == "weights" else hashlib.sha256(path.read_bytes()).hexdigest()
        if actual != expected:
            raise ValueError(f"{kind}_sha256 mismatch")


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"non-standard JSON constant {token!r} is forbidden")


def _loads_strict_json(text: str) -> Any:
    return json.loads(text, parse_constant=_reject_json_constant)


def compute_passport_sha256(payload: dict[str, Any]) -> str:
    """Compute canonical SHA-256 hex digest over passport fields excluding passport_sha256."""
    body = {k: v for k, v in payload.items() if k != "passport_sha256"}
    canonical = json.dumps(
        body,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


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
    """Verify schema, PASS verdict, integrity digest, preset results, and expiry without importing SE."""
    try:
        raw = _loads_strict_json(Path(passport_path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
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
    raw_schema = raw.get("schema_version")
    raw_verdict = raw.get("verdict")
    schema = raw_schema if isinstance(raw_schema, str) else ""
    verdict = raw_verdict if isinstance(raw_verdict, str) else ""
    errs: list[str] = []

    if not isinstance(raw_schema, str) or schema not in {STRATEGY_PASSPORT_SCHEMA, PORTFOLIO_PASSPORT_SCHEMA}:
        errs.append(f"unsupported passport schema_version={raw_schema!r}")
    if not isinstance(raw_verdict, str) or verdict != "PASS":
        errs.append(f"passport verdict={raw_verdict!r} is not PASS")

    # Tamper-proof canonical SHA-256 verification (required for strategy_passport/1.0; verified if present on portfolio_passport/1.0)
    declared_sha = raw.get("passport_sha256")
    if schema == STRATEGY_PASSPORT_SCHEMA:
        if not isinstance(declared_sha, str) or not declared_sha.strip():
            errs.append("PASSPORT_TAMPERED: missing required passport_sha256 integrity digest")
        else:
            try:
                actual_sha = compute_passport_sha256(raw)
            except ValueError as exc:
                return PassportCheckResult(False, schema, verdict, (f"invalid passport: {exc}",))
            if declared_sha != actual_sha:
                errs.append(
                    f"PASSPORT_TAMPERED: passport_sha256 mismatch "
                    f"(expected {declared_sha[:12]}, got {actual_sha[:12]})"
                )
    elif declared_sha is not None:
        if not isinstance(declared_sha, str) or not declared_sha.strip():
            errs.append("PASSPORT_TAMPERED: malformed passport_sha256 integrity digest")
        else:
            actual_sha = compute_passport_sha256(raw)
            if declared_sha != actual_sha:
                errs.append(
                    f"PASSPORT_TAMPERED: passport_sha256 mismatch "
                    f"(expected {declared_sha[:12]}, got {actual_sha[:12]})"
                )

    # Rejection reasons must be empty on a PASS passport
    raw_reasons = raw.get("reasons")
    if raw_reasons is not None and (not isinstance(raw_reasons, list) or len(raw_reasons) > 0):
        errs.append("PASSPORT_INCONSISTENT: PASS passport contains non-empty or non-list rejection reasons")

    if schema == STRATEGY_PASSPORT_SCHEMA:
        if raw.get("mode") != "entrypoint":
            errs.append(f"strategy passport mode={raw.get('mode')!r} must be 'entrypoint'")
        for req_field in ("strategy_id", "family_id", "track", "logic_sha256"):
            req_val = raw.get(req_field)
            if not isinstance(req_val, str) or not req_val.strip():
                errs.append(f"PASSPORT_MISSING_FIELD: missing or blank required field {req_field!r}")
        raw_approved = raw.get("approved_presets")
        raw_pr = raw.get("preset_results")
        if raw_pr is None:
            preset_results: dict[str, Any] = {}
            errs.append("PASSPORT_INCONSISTENT: missing required preset_results")
        elif not isinstance(raw_pr, dict):
            preset_results = {}
            errs.append(f"PASSPORT_INCONSISTENT: preset_results must be a dict, got {type(raw_pr).__name__}")
        else:
            preset_results = raw_pr
        raw_rej = raw.get("rejected_presets")
        if raw_rej is not None and not isinstance(raw_rej, dict):
            errs.append(f"PASSPORT_INCONSISTENT: rejected_presets must be a dict, got {type(raw_rej).__name__}")
            rejected_keys: set[str] = set()
        else:
            rejected_keys = set(raw_rej.keys()) if isinstance(raw_rej, dict) else set()

        if not isinstance(raw_approved, list) or not raw_approved:
            errs.append("strategy passport must provide a non-empty list of approved_presets")
        else:
            seen_presets: set[str] = set()
            for item in raw_approved:
                if not isinstance(item, str) or not item.strip():
                    errs.append("strategy passport approved_presets must contain non-empty strings")
                    continue
                if item in seen_presets:
                    errs.append(f"PASSPORT_INCONSISTENT: duplicate approved preset {item!r}")
                    continue
                seen_presets.add(item)
                if item in rejected_keys:
                    errs.append(
                        f"PASSPORT_INCONSISTENT: preset {item!r} listed in both approved_presets and rejected_presets"
                    )
                info = preset_results.get(item)
                if not isinstance(info, dict):
                    errs.append(f"PASSPORT_INCONSISTENT: approved preset {item!r} missing from preset_results")
                    continue
                if info.get("passed") is not True:
                    errs.append(
                        f"PASSPORT_INCONSISTENT: approved preset {item!r} has passed={info.get('passed')!r}"
                    )
                declared_preset_name = info.get("preset")
                if declared_preset_name is not None and declared_preset_name != item:
                    errs.append(
                        f"PASSPORT_INCONSISTENT: preset_results[{item!r}].preset={declared_preset_name!r} mismatch"
                    )
                try:
                    _verify_preset_evidence(Path(passport_path).parent, info)
                except Exception as exc:
                    errs.append(f"PASSPORT_INCONSISTENT: invalid evidence for preset {item!r}: {exc}")
            if expected_preset is not None and expected_preset not in seen_presets:
                errs.append(
                    f"preset {expected_preset!r} not in approved_presets={raw_approved}"
                )
    elif schema == PORTFOLIO_PASSPORT_SCHEMA:
        raw_pid = raw.get("portfolio_id")
        if not isinstance(raw_pid, str) or not raw_pid.strip():
            errs.append("PASSPORT_MISSING_FIELD: missing or blank required portfolio_id")
        raw_sleeves = raw.get("sleeves")
        if raw_sleeves is not None and (not isinstance(raw_sleeves, list) or not raw_sleeves):
            errs.append("portfolio passport has empty or non-list sleeves")
        if expected_preset is not None:
            raw_approved = raw.get("approved_presets")
            if isinstance(raw_approved, list) and raw_approved:
                if expected_preset not in raw_approved:
                    errs.append(
                        f"preset {expected_preset!r} not in portfolio approved_presets={raw_approved}"
                    )
            else:
                bound = raw.get("preset") or raw.get("portfolio_id")
                if not isinstance(bound, str) or bound != expected_preset:
                    errs.append(
                        f"portfolio passport preset {bound!r} does not match expected_preset={expected_preset!r}"
                    )

    ref_now = now or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    exp_raw = raw.get("expires_at")
    exp_dt: datetime | None = None
    if schema == STRATEGY_PASSPORT_SCHEMA and (not isinstance(exp_raw, str) or not exp_raw.strip()):
        errs.append(f"passport missing or invalid expires_at timestamp: {exp_raw!r}")
    elif exp_raw is not None:
        if not isinstance(exp_raw, str) or not exp_raw.strip():
            errs.append(f"passport missing or invalid expires_at timestamp: {exp_raw!r}")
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

    issued_raw = raw.get("issued_at")
    if schema == STRATEGY_PASSPORT_SCHEMA and (not isinstance(issued_raw, str) or not issued_raw.strip()):
        errs.append("PASSPORT_MISSING_FIELD: missing required issued_at")
    elif issued_raw is not None:
        if not isinstance(issued_raw, str) or not issued_raw.strip():
            errs.append("PASSPORT_MISSING_FIELD: invalid issued_at")
        else:
            try:
                issued_dt = datetime.fromisoformat(issued_raw.replace("Z", "+00:00"))
            except ValueError:
                errs.append(f"invalid issued_at timestamp: {issued_raw!r}")
            else:
                if issued_dt.tzinfo is None:
                    issued_dt = issued_dt.replace(tzinfo=timezone.utc)
                if issued_dt > ref_now + timedelta(days=1):
                    errs.append(f"PASSPORT_INCONSISTENT: future-dated issued_at ({issued_raw}) > now")
                if exp_dt is not None and issued_dt > exp_dt:
                    errs.append(f"PASSPORT_INCONSISTENT: issued_at ({issued_raw}) > expires_at ({exp_raw})")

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
    "compute_passport_sha256",
    "enforce_admission_passport",
    "verify_admission_passport",
]
