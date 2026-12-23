from __future__ import annotations

from short_alpha_admission.infrastructure.files import canonical_json_dumps

import hashlib
import os
from dataclasses import replace
from pathlib import Path
from typing import Any

from short_alpha_admission.config import (
    AppConfig, RunConfig, app_config_payload, apply_overrides, default_app_config,
)


def project_root() -> Path:
    return Path(os.environ.get("SAA_PROJECT_ROOT", Path.cwd())).expanduser().resolve()


def resolve_app_config(set_values: list[str] | None) -> tuple[AppConfig, dict[str, Any]]:
    project = project_root()
    config = default_app_config(project)
    config, set_sources = apply_overrides(config, list(set_values or []))
    sources: dict[str, Any] = {
        "schema_version": "config_sources/1.0",
        "precedence": ["PYTHON_DEFAULTS", "PYTHON_PRESET", "ENVIRONMENT", "CLI", "CLI_SET"],
        "python_defaults": "short_alpha_admission.config.app",
        "environment": {
            key: os.environ[key]
            for key in ("SAA_PROJECT_ROOT", "SAA_DATA_ROOT", "SAA_STATE_ROOT")
            if key in os.environ
        },
        "overrides": set_sources,
    }
    return config, sources


def generated_run_id(command: str, trade_date: str, config_sha256: str) -> str:
    material = f"{command}\0{trade_date}\0{config_sha256}".encode("utf-8")
    return f"{command}_{trade_date.replace('-', '')}_{hashlib.sha256(material).hexdigest()[:12]}"


def resolve_runtime_paths(config: RunConfig, app: AppConfig) -> RunConfig:
    """Apply environment-resolved paths before computing runtime identity."""
    return replace(config, data=replace(config.data, root=str(app.paths.data_root)))


def emit_plan(
    *, command: str, config: AppConfig, sources: dict[str, Any],
    trade_date: str | None, targets: list[str], stages: list[str],
    runtime_configs: list[dict[str, Any]] | None = None,
) -> int:
    print(canonical_json_dumps({
        "schema_version": "command_plan/1.0",
        "command": command,
        "write_business_data": False,
        "trade_date": trade_date,
        "resolved_config": app_config_payload(config),
        "config_sources": sources,
        "runtime_configs": runtime_configs or [],
        "targets": targets,
        "stages": stages,
    }, ensure_ascii=False, indent=2, sort_keys=True, sanitize_non_finite=True))
    return 0


def add_common_arguments(parser, *, date: bool = False) -> None:
    if date:
        parser.add_argument("--date", help="trade date; defaults to the latest completed session")
    parser.add_argument(
        "--set", action="append", default=[], metavar="PATH=VALUE",
        help="strict typed override of a Python config value",
    )
    parser.add_argument("--plan", action="store_true", help="resolve and validate without business writes")


__all__ = [
    "add_common_arguments", "emit_plan", "generated_run_id", "project_root",
    "resolve_app_config", "resolve_runtime_paths",
]
