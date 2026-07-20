#!/usr/bin/env python3
"""Run and freeze an immutable legacy short-alpha review baseline."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

import yaml


ROOT = Path(__file__).resolve().parents[1]
PROJECT_DIR = ROOT
LEGACY_SOURCE_ROOT = Path(os.environ.get("SAA_LEGACY_SOURCE_ROOT", ROOT)).expanduser()
ANALYSIS_V2_ROOT = Path(os.environ.get("SAA_ANALYSIS_V2_ROOT", ROOT / "vendor" / "analysis_v2"))
LEGACY_SCRIPT = LEGACY_SOURCE_ROOT / "scripts" / "short_alpha_review.py"
ANALYSIS_V2_LOCK = PROJECT_DIR / "dependency" / "analysis_v2.lock.yaml"
DEFAULT_RUNS_ROOT = ROOT / "var" / "short_alpha_review" / "runs"
DEFAULT_FACTOR_DIR = ANALYSIS_V2_ROOT / "data_cache" / "factors"
DEFAULT_MARKET_DIR = (
    ANALYSIS_V2_ROOT
    / "data_cache"
    / "market_data"
    / "daily"
    / "stock_daily"
)
TZ = ZoneInfo("Asia/Shanghai")
CHUNK_SIZE = 4 * 1024 * 1024


@dataclass(frozen=True)
class LegacyRunConfig:
    start: str
    end: str | None
    cost: float
    universe: str
    e5c_top_pct: float
    e5c_hold_days: int
    moneyflow_top_n: int
    moneyflow_hold_days: int
    min_amount_cny: float
    factor_dir: str
    market_dir: str


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def display_path(path: Path) -> dict[str, str]:
    resolved = path.resolve()
    for scope, root in (("qsearch", ROOT), ("analysis_v2", ANALYSIS_V2_ROOT)):
        try:
            return {"scope": scope, "path": str(resolved.relative_to(root.resolve()))}
        except ValueError:
            continue
    return {"scope": "absolute", "path": str(resolved)}


def fingerprint_file(path: Path) -> dict[str, Any]:
    stat = path.stat()
    return {
        **display_path(path),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "sha256": sha256_file(path),
    }


def git_snapshot(repo: Path) -> dict[str, Any]:
    def git(*args: str, binary: bool = False) -> str | bytes:
        result = subprocess.run(
            ["git", "-C", str(repo), *args],
            check=True,
            capture_output=True,
            text=not binary,
        )
        return result.stdout

    status_text = str(git("status", "--porcelain=v1", "--untracked-files=all"))
    tracked_diff = bytes(git("diff", "--binary", "HEAD", binary=True))
    return {
        "repository": str(repo.resolve()),
        "commit": str(git("rev-parse", "HEAD")).strip(),
        "branch": str(git("branch", "--show-current")).strip(),
        "dirty": bool(status_text.strip()),
        "status_porcelain": status_text.splitlines(),
        "tracked_diff_sha256": sha256_bytes(tracked_diff),
    }


def select_universe_file(pool: str) -> Path:
    preferred = ROOT / "data" / "universe" / f"{pool}_2026-06.txt"
    if preferred.exists():
        return preferred
    candidates = sorted((ROOT / "data" / "universe").glob(f"{pool}_*.txt"))
    if not candidates:
        raise FileNotFoundError(f"No universe file found for {pool}")
    return candidates[-1]


def read_universe(path: Path) -> list[str]:
    return [line.strip() for line in path.read_text().splitlines() if line.strip()]


def discover_inputs(
    config: LegacyRunConfig,
) -> tuple[dict[str, list[Path]], list[Path]]:
    groups: dict[str, list[Path]] = {}
    missing_expected: list[Path] = []

    factor_dir = Path(config.factor_dir)
    groups["e5c_factor_cache"] = sorted(factor_dir.rglob("factors.parquet"))

    market_files = []
    for partition in sorted(Path(config.market_dir).glob("date=*")):
        date_text = partition.name.removeprefix("date=")
        if date_text < config.start or (config.end and date_text > config.end):
            continue
        data_file = partition / "data.parquet"
        if data_file.exists():
            market_files.append(data_file)
    groups["e5c_market_cache"] = market_files

    groups["industry_heat_outputs"] = [
        LEGACY_SOURCE_ROOT / "output" / "d1d3_alpha_poc" / "focused_daily_signals.csv",
        LEGACY_SOURCE_ROOT / "output" / "d1d3_alpha_poc" / "focused_stock_signals.csv",
    ]

    lhb_candidates = [
        ROOT / "data" / "tushare" / "lhb_detail" / "lhb_detail_full.parquet",
        ROOT / "data" / "lhb_full.parquet",
    ]
    selected_lhb = next((path for path in lhb_candidates if path.exists()), None)
    groups["lhb_source"] = [selected_lhb] if selected_lhb else []

    universe_file = select_universe_file(config.universe)
    codes = read_universe(universe_file)
    groups["universe"] = [universe_file]

    stock_files = []
    moneyflow_files = []
    for code in codes:
        stem = code.replace(".", "_")
        stock_file = ROOT / "data" / "stocks" / f"{stem}.parquet"
        moneyflow_file = ROOT / "data" / "tushare" / "moneyflow" / f"{stem}.parquet"
        if stock_file.exists():
            stock_files.append(stock_file)
        else:
            missing_expected.append(stock_file)
        if moneyflow_file.exists():
            moneyflow_files.append(moneyflow_file)
        else:
            missing_expected.append(moneyflow_file)
    groups["stock_ohlcv"] = stock_files
    groups["moneyflow"] = moneyflow_files

    daily_basic_all = (
        ROOT / "data" / "tushare" / "daily_basic" / "all_daily_basic.parquet"
    )
    if daily_basic_all.exists():
        groups["daily_basic"] = [daily_basic_all]
    else:
        daily_basic_files = []
        for code in codes:
            path = (
                ROOT
                / "data"
                / "tushare"
                / "daily_basic"
                / f"{code.replace('.', '_')}.parquet"
            )
            if path.exists():
                daily_basic_files.append(path)
            else:
                missing_expected.append(path)
        groups["daily_basic"] = daily_basic_files

    missing_groups = [name for name, paths in groups.items() if not paths]
    missing_files = [path for paths in groups.values() for path in paths if not path.exists()]
    if missing_groups or missing_files:
        raise RuntimeError(
            f"Missing input groups={missing_groups}, files={[str(p) for p in missing_files]}"
        )
    return groups, sorted(set(missing_expected))


def fingerprint_inputs(
    groups: dict[str, list[Path]], workers: int
) -> list[dict[str, Any]]:
    memberships: dict[Path, set[str]] = {}
    for group, paths in groups.items():
        for path in paths:
            memberships.setdefault(path.resolve(), set()).add(group)
    paths = sorted(memberships)
    with ThreadPoolExecutor(max_workers=workers) as executor:
        records = list(executor.map(fingerprint_file, paths))
    for path, record in zip(paths, records, strict=True):
        record["groups"] = sorted(memberships[path])
    return records


def assert_inputs_stable(records: Iterable[dict[str, Any]]) -> None:
    for record in records:
        root = ROOT if record["scope"] == "qsearch" else ANALYSIS_V2_ROOT
        path = root / record["path"]
        stat = path.stat()
        if stat.st_size != record["size"] or stat.st_mtime_ns != record["mtime_ns"]:
            raise RuntimeError(f"Input changed while baseline was running: {path}")


def package_versions() -> dict[str, str]:
    versions = {}
    for package in ("numpy", "pandas", "pyarrow", "PyYAML"):
        versions[package] = importlib.metadata.version(package)
    return versions


def run_legacy(
    python: Path, config: LegacyRunConfig, staging: Path
) -> tuple[list[str], str]:
    command = [
        str(python),
        str(LEGACY_SCRIPT),
        "--start",
        config.start,
        "--cost",
        str(config.cost),
        "--out-dir",
        str(staging),
        "--universe",
        config.universe,
        "--e5c-top-pct",
        str(config.e5c_top_pct),
        "--e5c-hold-days",
        str(config.e5c_hold_days),
        "--moneyflow-top-n",
        str(config.moneyflow_top_n),
        "--moneyflow-hold-days",
        str(config.moneyflow_hold_days),
        "--min-amount-cny",
        str(config.min_amount_cny),
        "--factor-dir",
        config.factor_dir,
        "--market-dir",
        config.market_dir,
    ]
    if config.end:
        command.extend(["--end", config.end])
    result = subprocess.run(
        command,
        cwd=ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    log = result.stdout
    (staging / "legacy_run.log").write_text(log, encoding="utf-8")
    if result.returncode:
        tail = "\n".join(log.splitlines()[-40:])
        raise RuntimeError(
            f"Legacy review failed with exit code {result.returncode}; "
            f"log={staging / 'legacy_run.log'}\n{tail}"
        )
    return command, log


def analysis_v2_provenance() -> dict[str, Any]:
    lock = yaml.safe_load(ANALYSIS_V2_LOCK.read_text(encoding="utf-8"))
    wheel = ROOT / lock["artifact"]["path"]
    actual_hash = sha256_file(wheel)
    expected_hash = lock["artifact"]["sha256"]
    if actual_hash != expected_hash:
        raise RuntimeError(
            f"analysis_v2 wheel hash mismatch: {actual_hash} != {expected_hash}"
        )
    return {
        "lock_file": str(ANALYSIS_V2_LOCK.relative_to(ROOT)),
        "lock_file_sha256": sha256_file(ANALYSIS_V2_LOCK),
        "status": lock["status"],
        "declared_version": lock["reference_source"]["declared_version"],
        "release_commit": lock["reference_source"]["commit"],
        "release_tag": lock["reference_source"].get("tag"),
        "wheel_path": str(wheel.relative_to(ROOT)),
        "wheel_sha256": actual_hash,
        "contract_version": lock["bridge"]["contract_version"],
        "verification": lock.get("verification", {}),
        "primary_worktree": git_snapshot(ANALYSIS_V2_ROOT),
    }


def artifact_records(directory: Path) -> list[dict[str, Any]]:
    records = []
    for path in sorted(directory.iterdir()):
        if path.is_file() and path.name not in {"manifest.json", "manifest.sha256"}:
            records.append(
                {
                    "path": path.name,
                    "size": path.stat().st_size,
                    "sha256": sha256_file(path),
                }
            )
    return records


def make_read_only(directory: Path) -> None:
    for path in directory.rglob("*"):
        if path.is_file():
            path.chmod(0o444)
        elif path.is_dir():
            path.chmod(0o555)
    directory.chmod(0o555)


def freeze(
    run_id: str,
    config: LegacyRunConfig,
    runs_root: Path,
    python: Path,
    workers: int,
) -> Path:
    target = runs_root / run_id
    if target.exists():
        raise FileExistsError(f"Immutable baseline already exists: {target}")

    qsearch_git_before_run = git_snapshot(ROOT)
    analysis_v2_before_run = analysis_v2_provenance()

    groups, missing_expected = discover_inputs(config)
    file_count = len({path.resolve() for paths in groups.values() for path in paths})
    print(f"[freeze] hashing {file_count} input files", flush=True)
    input_records = fingerprint_inputs(groups, workers)
    missing_records = [display_path(path) for path in missing_expected]

    staging_root = runs_root.parent / ".staging"
    staging_root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f"{run_id}-", dir=staging_root))
    started_at = datetime.now(TZ)
    try:
        command, _ = run_legacy(python, config, staging)
        assert_inputs_stable(input_records)

        old_manifest = staging / "manifest.json"
        legacy_summary = json.loads(old_manifest.read_text(encoding="utf-8"))
        old_manifest.replace(staging / "legacy_program_manifest.json")

        inventory = {
            "schema_version": "legacy_input_inventory/1.0",
            "files": input_records,
            "missing_expected_files": missing_records,
            "aggregate_sha256": sha256_bytes(canonical_json(input_records)),
        }
        inventory_path = staging / "input_inventory.json"
        inventory_path.write_text(
            json.dumps(inventory, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        config_dict = asdict(config)
        artifacts = artifact_records(staging)
        completed_at = datetime.now(TZ)
        manifest = {
            "schema_version": "legacy_baseline_manifest/1.0",
            "run_id": run_id,
            "immutable": True,
            "status": "complete",
            "started_at": started_at.isoformat(),
            "completed_at": completed_at.isoformat(),
            "timezone": "Asia/Shanghai",
            "purpose": "pre-migration golden baseline for scripts/short_alpha_review.py",
            "configuration": {
                "values": config_dict,
                "sha256": sha256_bytes(canonical_json(config_dict)),
            },
            "command": command,
            "code": {
                "qsearch_git": qsearch_git_before_run,
                "legacy_script": fingerprint_file(LEGACY_SCRIPT),
                "freezer": fingerprint_file(Path(__file__)),
            },
            "analysis_v2": analysis_v2_before_run,
            "environment": {
                "python": sys.version,
                "python_executable": str(python),
                "platform": platform.platform(),
                "packages": package_versions(),
            },
            "inputs": {
                "file_count": len(input_records),
                "group_counts": {name: len(paths) for name, paths in groups.items()},
                "missing_expected_count": len(missing_records),
                "inventory_path": inventory_path.name,
                "inventory_sha256": sha256_file(inventory_path),
                "aggregate_sha256": inventory["aggregate_sha256"],
                "unchanged_during_run": True,
            },
            "legacy_program_summary": legacy_summary,
            "outputs": {
                "file_count": len(artifacts),
                "files": artifacts,
                "aggregate_sha256": sha256_bytes(canonical_json(artifacts)),
            },
        }
        manifest_path = staging / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (staging / "manifest.sha256").write_text(
            f"{sha256_file(manifest_path)}  manifest.json\n", encoding="utf-8"
        )

        runs_root.mkdir(parents=True, exist_ok=True)
        staging.replace(target)
        make_read_only(target)
        return target
    except Exception:
        failed = staging.with_name(f"{staging.name}.failed")
        if staging.exists() and not failed.exists():
            staging.replace(failed)
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", default="legacy_baseline_20260712")
    parser.add_argument("--runs-root", type=Path, default=DEFAULT_RUNS_ROOT)
    parser.add_argument("--python", type=Path, default=ROOT / ".venv" / "bin" / "python")
    parser.add_argument("--hash-workers", type=int, default=min(8, os.cpu_count() or 1))
    parser.add_argument("--start", default="2021-01-01")
    parser.add_argument("--end", default=None)
    parser.add_argument("--cost", type=float, default=0.0015)
    parser.add_argument("--universe", default="CSI1000")
    parser.add_argument("--e5c-top-pct", type=float, default=0.30)
    parser.add_argument("--e5c-hold-days", type=int, default=10)
    parser.add_argument("--moneyflow-top-n", type=int, default=30)
    parser.add_argument("--moneyflow-hold-days", type=int, default=5)
    parser.add_argument("--min-amount-cny", type=float, default=20_000_000)
    parser.add_argument("--factor-dir", default=str(DEFAULT_FACTOR_DIR))
    parser.add_argument("--market-dir", default=str(DEFAULT_MARKET_DIR))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = LegacyRunConfig(
        start=args.start,
        end=args.end,
        cost=args.cost,
        universe=args.universe,
        e5c_top_pct=args.e5c_top_pct,
        e5c_hold_days=args.e5c_hold_days,
        moneyflow_top_n=args.moneyflow_top_n,
        moneyflow_hold_days=args.moneyflow_hold_days,
        min_amount_cny=args.min_amount_cny,
        factor_dir=str(Path(args.factor_dir).resolve()),
        market_dir=str(Path(args.market_dir).resolve()),
    )
    target = freeze(
        args.run_id,
        config,
        args.runs_root.resolve(),
        args.python.absolute(),
        args.hash_workers,
    )
    print(f"[freeze] frozen baseline: {target}")
    print(f"[freeze] manifest sha256: {sha256_file(target / 'manifest.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
