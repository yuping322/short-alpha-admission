from __future__ import annotations

from dataclasses import replace

from short_alpha_admission.plugins.configs import run_config
from short_alpha_admission.plugins.data_sources import data_source_catalog


def run_refresh(*, date: str, profile_ids: list[str], app) -> dict[str, object]:
    project = app.paths.project_root
    catalog = data_source_catalog()
    results: dict[str, object] = {}
    status = "COMPLETE"
    for profile_id in profile_ids:
        runtime = run_config(profile_id, project_root=project)
        runtime = replace(runtime, data=replace(runtime.data, root=str(app.paths.data_root)))
        result = catalog.refresh_runtime(
            project_root=project, data_root=app.paths.data_root,
            profile=runtime, trade_date=date, settings=app.refresh,
        )
        results[profile_id] = result
        if str(result.get("status")) not in {"DATA_READY", "CURRENT", "SKIPPED", "PASS"}:
            status = "BLOCKED"
    return {"status": status, "trade_date": date, "profiles": results}


__all__ = ["run_refresh"]
