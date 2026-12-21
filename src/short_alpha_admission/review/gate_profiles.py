"""Track-specific admission & capital-tier gate profiles for SAA evaluation.

Decouples evaluation thresholds from hardcoded function defaults so pure-equity
low-frequency, short-cycle, orthogonal ETF, and event-driven tracks can each
enforce realistic turnover, concentration, stress-retention, and multi-capital-tier
execution penetration (50w / 100w / 10M) rules.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class EvaluationGateProfile:
    """Versioned admission + execution-penetration threshold profile for one track."""

    profile_id: str
    description: str
    max_annual_turnover: float = 24.0
    max_concentration: float = 0.60
    max_untradable_weight_pct: float = 0.02
    min_stress_2x_retention: float = 0.50
    min_stress_open_retention: float = 0.65
    min_fill_ratio: float = 0.50
    max_lot_too_small_rate: float = 0.30
    min_avg_capital_usage: float = 0.25
    capital_tiers: tuple[str, ...] = ("50w", "100w", "10M")

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["capital_tiers"] = list(self.capital_tiers)
        return payload


_BUILTIN_PROFILES: dict[str, EvaluationGateProfile] = {
    "pure_equity_lowfreq": EvaluationGateProfile(
        profile_id="pure_equity_lowfreq",
        description="A-share pure-equity low-frequency / periodic-rebalance stock engines (e.g. 20d/30d/60d).",
        max_annual_turnover=24.0,
        max_concentration=0.60,
        max_untradable_weight_pct=0.02,
        min_stress_2x_retention=0.50,
        min_stress_open_retention=0.65,
        min_fill_ratio=0.60,
        max_lot_too_small_rate=0.25,
        min_avg_capital_usage=0.35,
        capital_tiers=("50w", "100w", "10M"),
    ),
    "short_cycle": EvaluationGateProfile(
        profile_id="short_cycle",
        description="High-turnover short-horizon A-share stock engines (1d-10d holding).",
        max_annual_turnover=60.0,
        max_concentration=0.55,
        max_untradable_weight_pct=0.02,
        min_stress_2x_retention=0.45,
        min_stress_open_retention=0.60,
        min_fill_ratio=0.50,
        max_lot_too_small_rate=0.30,
        min_avg_capital_usage=0.25,
        capital_tiers=("50w", "100w"),
    ),
    "etf_orthogonal": EvaluationGateProfile(
        profile_id="etf_orthogonal",
        description="Liquid ETF rotation, cross-timezone overnight panic MR (C2), and bond-park engines.",
        max_annual_turnover=40.0,
        max_concentration=0.75,
        max_untradable_weight_pct=0.01,
        min_stress_2x_retention=0.60,
        min_stress_open_retention=0.70,
        min_fill_ratio=0.80,
        max_lot_too_small_rate=0.05,
        min_avg_capital_usage=0.20,
        capital_tiers=("50w", "100w", "10M"),
    ),
    "event_driven": EvaluationGateProfile(
        profile_id="event_driven",
        description="Sparse event-driven sleeves (index rebalance announcements, PEAD, GDHS).",
        max_annual_turnover=30.0,
        max_concentration=0.65,
        max_untradable_weight_pct=0.02,
        min_stress_2x_retention=0.50,
        min_stress_open_retention=0.65,
        min_fill_ratio=0.55,
        max_lot_too_small_rate=0.25,
        min_avg_capital_usage=0.15,
        capital_tiers=("50w", "100w", "10M"),
    ),
    "high_attack_spear": EvaluationGateProfile(
        profile_id="high_attack_spear",
        description=(
            "High-attack barbell right-end offensive spear track (target 30%-50% CAGR, "
            "Sortino & upside-capture primary, higher concentration, no mandatory industry "
            "neutrality or cash drag; strict PIT/T+1/cost/tradability redlines unchanged)."
        ),
        max_annual_turnover=45.0,
        max_concentration=0.80,
        max_untradable_weight_pct=0.02,
        min_stress_2x_retention=0.45,
        min_stress_open_retention=0.60,
        min_fill_ratio=0.55,
        max_lot_too_small_rate=0.30,
        min_avg_capital_usage=0.20,
        capital_tiers=("50w", "100w", "10M"),
    ),
}


def list_gate_profiles() -> tuple[str, ...]:
    """Return sorted built-in gate profile IDs."""
    return tuple(sorted(_BUILTIN_PROFILES))


def load_gate_profile(profile: str | EvaluationGateProfile) -> EvaluationGateProfile:
    """Resolve a built-in profile name or pass through an EvaluationGateProfile instance."""
    if isinstance(profile, EvaluationGateProfile):
        return profile
    key = str(profile).strip()
    if key not in _BUILTIN_PROFILES:
        valid = ", ".join(list_gate_profiles())
        raise KeyError(f"Unknown evaluation gate profile {key!r}; expected one of: {valid}")
    return _BUILTIN_PROFILES[key]


def load_gate_profile_from_yaml(path: str | Path, profile_id: str | None = None) -> EvaluationGateProfile:
    """Load a custom EvaluationGateProfile from a YAML file (single profile or keyed mapping)."""
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected YAML mapping in {path}")
    if "profiles" in raw and isinstance(raw["profiles"], dict):
        mapping = raw["profiles"]
        key = profile_id or next(iter(mapping))
        if key not in mapping:
            raise KeyError(f"Profile {key!r} not found in {path}")
        cfg = dict(mapping[key])
        cfg.setdefault("profile_id", key)
    else:
        cfg = dict(raw)
        if profile_id:
            cfg.setdefault("profile_id", profile_id)
    if "capital_tiers" in cfg and isinstance(cfg["capital_tiers"], list):
        cfg["capital_tiers"] = tuple(str(t) for t in cfg["capital_tiers"])
    cfg.setdefault("description", f"Custom profile loaded from {Path(path).name}")
    return EvaluationGateProfile(**cfg)


__all__ = [
    "EvaluationGateProfile",
    "list_gate_profiles",
    "load_gate_profile",
    "load_gate_profile_from_yaml",
]
