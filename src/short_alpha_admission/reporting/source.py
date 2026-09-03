from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from short_alpha_admission.infrastructure.files import sha256_file


class ReviewSourceError(RuntimeError):
    """Raised when an immutable run cannot be safely used for reporting."""


_STRATEGY_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")


def validate_strategy_id(value: Any) -> str:
    """Validate an identifier before using it as a directory or file name."""
    if not isinstance(value, str) or not _STRATEGY_ID.fullmatch(value):
        raise ReviewSourceError(f"invalid strategy_id: {value!r}")
    return value


def _contained_path(root: Path, relative: str) -> Path:
    """Resolve a relative artifact path without allowing namespace escape."""
    if not isinstance(relative, str) or not relative:
        raise ReviewSourceError(f"invalid relative artifact path: {relative!r}")
    root = root.resolve()
    candidate = Path(relative)
    if candidate.is_absolute():
        raise ReviewSourceError(f"artifact path escapes run directory: {relative}")
    resolved = (root / candidate).resolve()
    if resolved != root and root not in resolved.parents:
        raise ReviewSourceError(f"artifact path escapes run directory: {relative}")
    return resolved


def _read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class RunSource:
    path: Path
    manifest: dict[str, Any]
    manifest_sha256: str
    warnings: tuple[str, ...]

    @classmethod
    def open(cls, path: Path, verify_hashes: bool = True) -> "RunSource":
        path = path.expanduser().resolve()
        manifest_path = path / "manifest.json"
        if not manifest_path.exists():
            raise ReviewSourceError(f"manifest.json is required: {path}")
        manifest = _read_json(manifest_path, {})
        if not isinstance(manifest, dict):
            raise ReviewSourceError("manifest.json must contain an object")
        warnings: list[str] = []
        artifacts = manifest.get("artifacts")
        if not isinstance(artifacts, dict) or not artifacts:
            warnings.append("ARTIFACT_HASHES_MISSING")
            artifacts = {}
        if verify_hashes:
            if not artifacts:
                raise ReviewSourceError("manifest must contain non-empty artifact hashes")
            for relative, expected in artifacts.items():
                artifact = _contained_path(path, relative)
                if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
                    raise ReviewSourceError(f"invalid artifact hash: {relative}")
                if not artifact.exists():
                    raise ReviewSourceError(f"manifest artifact is missing: {relative}")
                actual = sha256_file(artifact)
                if actual != expected:
                    raise ReviewSourceError(f"artifact hash mismatch: {relative}")
            actual_files = {
                str(item.relative_to(path))
                for item in path.rglob("*")
                if item.is_file() and item.name != "manifest.json" and "__pycache__" not in item.parts
            }
            undeclared = sorted(actual_files - set(artifacts))
            if undeclared:
                raise ReviewSourceError(
                    "run contains unhashed artifact(s): " + ", ".join(undeclared[:5])
                )
        if not manifest.get("run_id"):
            warnings.append("RUN_ID_MISSING")
        return cls(path, manifest, sha256_file(manifest_path), tuple(warnings))

    @property
    def run_id(self) -> str:
        return str(self.manifest.get("run_id", self.path.name))

    @property
    def strategy_ids(self) -> list[str]:
        strategies = self.manifest.get("strategies", [])
        if not isinstance(strategies, list):
            raise ReviewSourceError("manifest strategies must contain a list")
        try:
            return [validate_strategy_id(item["strategy_id"]) for item in strategies]
        except (KeyError, TypeError) as exc:
            raise ReviewSourceError("every manifest strategy must declare strategy_id") from exc

    def optional_json(self, name: str, default: Any = None) -> Any:
        return _read_json(_contained_path(self.path, name), default)

    def optional_csv(self, name: str) -> pd.DataFrame:
        path = _contained_path(self.path, name)
        return pd.read_csv(path) if path.exists() else pd.DataFrame()

    def optional_parquet(self, name: str) -> pd.DataFrame:
        path = _contained_path(self.path, name)
        return pd.read_parquet(path) if path.exists() else pd.DataFrame()

    def strategy_path(self, strategy_id: str) -> Path:
        strategy_id = validate_strategy_id(strategy_id)
        path = _contained_path(self.path / "strategies", strategy_id)
        if not path.is_dir():
            raise ReviewSourceError(f"strategy directory is missing: {strategy_id}")
        return path

    def strategy_artifact_path(self, strategy_id: str, name: str) -> Path:
        """Resolve an artifact from the run's declared primary scenario."""
        strategy_dir = self.strategy_path(strategy_id)
        scenarios_dir = strategy_dir / "scenarios"
        primary = str(self.manifest.get("primary_scenario", "")).strip()
        if not primary:
            raise ReviewSourceError("manifest primary_scenario is missing")
        return _contained_path(scenarios_dir, str(Path(primary) / name))

    def strategy_parquet(self, strategy_id: str, name: str) -> pd.DataFrame:
        path = self.strategy_artifact_path(strategy_id, name)
        return pd.read_parquet(path) if path.exists() else pd.DataFrame()


def json_safe(value: Any) -> Any:
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if isinstance(value, (pd.Int64Dtype,)):
        return int(value)
    if pd.isna(value) if not isinstance(value, (list, dict, tuple)) else False:
        return None
    if hasattr(value, "item"):
        try:
            return value.item()
        except Exception:
            pass
    return value


def records(frame: pd.DataFrame, limit: int | None = None) -> list[dict[str, Any]]:
    if frame.empty:
        return []
    out = frame.head(limit) if limit else frame
    return [
        {str(key): json_safe(value) for key, value in row.items()}
        for row in out.to_dict(orient="records")
    ]
