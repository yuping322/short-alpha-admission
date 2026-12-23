from __future__ import annotations

from pathlib import Path
from typing import Any

from short_alpha_admission.config.runtime import RunConfig

from .discovery import load_single_catalog


CONFIG_GROUP = "short_alpha_admission.configs"


def _catalog():
    loaded = load_single_catalog(
        CONFIG_GROUP,
        kind="runtime-config catalog",
        required_methods=("run_config", "policy", "decision", "profile_ids"),
    )
    if loaded is None:
        raise RuntimeError("runtime-config catalog could not be loaded")
    return loaded[1]


def profile_ids() -> tuple[str, ...]:
    return tuple(_catalog().profile_ids())


def run_config(profile_id: str, *, project_root: Path) -> RunConfig:
    value = _catalog().run_config(profile_id, project_root=Path(project_root))
    if not isinstance(value, RunConfig):
        raise TypeError(f"config preset did not return RunConfig: {profile_id}")
    return value


def policy(policy_id: str) -> dict[str, Any]:
    value = _catalog().policy(policy_id)
    if not isinstance(value, dict):
        raise TypeError(f"policy preset did not return a mapping: {policy_id}")
    return value


def decision(decision_id: str) -> dict[str, Any]:
    value = _catalog().decision(decision_id)
    if not isinstance(value, dict):
        raise TypeError(f"decision preset did not return a mapping: {decision_id}")
    return value


def legacy_profile_id(name: str, sha256: str | None = None) -> str | None:
    resolver = getattr(_catalog(), "legacy_profile_id", None)
    if not callable(resolver):
        return None
    value = resolver(name, sha256)
    return str(value) if value else None


__all__ = [
    "CONFIG_GROUP", "decision", "legacy_profile_id", "policy", "profile_ids",
    "run_config",
]
