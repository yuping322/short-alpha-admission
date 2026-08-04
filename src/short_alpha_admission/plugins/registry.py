from __future__ import annotations

from pathlib import Path
from ..contracts.strategy import StrategySpec
from .discovery import discover, load


def _catalog(project_root: Path):
    entries = discover("short_alpha_admission.registry", project_root=project_root)
    if not entries:
        raise RuntimeError(
            "no strategy extension is installed; install the sibling extensions project "
            "with `pip install -e ./extensions`"
        )
    catalogs = [load(entry) for entry in entries]
    if len(catalogs) != 1:
        raise RuntimeError("multiple strategy catalogs are installed; use one catalog extension")
    catalog = catalogs[0]
    if callable(catalog) and not hasattr(catalog, "build_registry"):
        catalog = catalog()
    if not hasattr(catalog, "build_registry"):
        raise TypeError("strategy catalog must expose build_registry(project_root)")
    return catalog


def build_registry(project_root: Path) -> dict[str, StrategySpec]:
    return dict(_catalog(Path(project_root)).build_registry(Path(project_root)))


def resolve_registry(project_root: Path, strategy_ids: list[str] | None = None) -> list[StrategySpec]:
    catalog = _catalog(Path(project_root))
    return list(catalog.resolve_registry(Path(project_root), strategy_ids))


__all__ = ["StrategySpec", "build_registry", "resolve_registry"]
