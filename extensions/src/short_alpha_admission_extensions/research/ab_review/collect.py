"""Collect published paper releases and incrementally preserve verifiable plan receipts."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
from tempfile import TemporaryDirectory
import zipfile
from short_alpha_admission.infrastructure.dates import SHANGHAI_TZ

import pandas as pd

from scripts import check_paper_ledgers as ledgers
from short_alpha_admission.infrastructure.files import (
    atomic_write_csv,
    atomic_write_json,
    atomic_write_text,
    sha256_file,
)
from ..paper_review import github
from ..paper_review.evidence import PATTERN

_FAILURES = (KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError)
# Leave API capacity for ledger checks, later jobs and publication on cold starts.
_MAX_NEW = 230


def _as_of() -> date:
    from .auto_market import TushareClient

    today = datetime.now(SHANGHAI_TZ).date()
    try:
        with TushareClient() as client:
            calendar = client.query(
                "trade_cal",
                exchange="SSE",
                start_date=(today - timedelta(days=35)).strftime("%Y%m%d"),
                end_date=(today - timedelta(days=1)).strftime("%Y%m%d"),
                fields="cal_date,is_open",
            )
        return ledgers.previous_session(calendar.to_dict("records"), today)
    except Exception:
        # Never copy provider exceptions or credentials into a public report.
        raise ValueError("无法确认上一交易日") from None


def _download(asset_id: int, path: Path) -> None:
    with path.open("xb") as stream:
        subprocess.run(
            [
                "gh",
                "api",
                "-H",
                "Accept: application/octet-stream",
                f"repos/{github.REPO}/releases/assets/{asset_id}",
            ],
            stdout=stream,
            stderr=subprocess.PIPE,
            timeout=210,
            check=True,
        )


def _release(root, expected, book, tag, name, revision):
    release = ledgers.github(f"releases/tags/{tag}")
    # The next settlement must never enter a prior-day report.
    ledgers.check_asset(release, name, expected, expected)
    asset = next(x for x in release["assets"] if x["name"] == name)
    digest = asset["digest"].removeprefix("sha256:")
    with TemporaryDirectory(dir=root.parent) as tmp:
        path = Path(tmp) / name
        _download(int(asset["id"]), path)
        if path.stat().st_size != asset["size"] or sha256_file(path) != digest:
            raise ValueError("release byte mismatch")
        # Check the ledger itself as well as the rolling Release label.
        latest = ""
        with tarfile.open(path, "r:*") as archive:
            for member in archive:
                match = PATTERN.search(member.name)
                if not member.isfile() or not match or match[2] != "manifest.json":
                    continue
                day = match[1]
                meta = json.load(archive.extractfile(member))
                if (
                    meta["run_id"] != book
                    or meta["trade_date"] != day
                    or meta["status"] != "COMPLETE"
                    or (day == str(expected) and meta["code_revision"] != revision)
                ):
                    raise ValueError("unexpected session identity")
                latest = max(latest, day)
        if latest != str(expected):
            raise ValueError("unexpected session boundary")
        path.rename(root / name)
    return digest


def _receipt(artifact, books):
    aid = int(artifact["id"])
    run = int(artifact["workflow_run"]["id"])
    try:
        raw = github.api(f"runs/{run}")
        details = json.loads(raw)
        book = books.get(details["path"])
        if (
            not book
            or details["head_repository"]["full_name"] != github.REPO
            or details["id"] != run
            or details["status"] != "completed"
        ):
            raise ValueError("untrusted paper workflow")

        if details["head_branch"] != "main" or details["event"] not in {
            "schedule",
            "workflow_dispatch",
        }:
            return dict(
                artifact_id=aid, name=artifact["name"], status="outside_scope", plans=0
            ), []

        def fetch(endpoint):
            return raw if endpoint == f"runs/{run}" else github.api(endpoint)

        rows = github.verify(artifact, fetch)
        if any(row["book"] != book for row in rows):
            raise ValueError("wrong paper book")
        status = "verified" if rows else "no_session_manifest"
    except (*_FAILURES, zipfile.BadZipFile) as exc:
        rows, status = [], type(exc).__name__
    return dict(
        artifact_id=aid, name=artifact["name"], status=status, plans=len(rows)
    ), rows


def _pending(known):
    page, pending = 1, {}
    while True:
        items = json.loads(github.api(f"artifacts?per_page=100&page={page}"))[
            "artifacts"
        ]
        for item in items:
            aid = int(item["id"])
            if (
                aid not in known
                and not item["expired"]
                and re.fullmatch(r"daily-paper-[A-Za-z0-9_-]+", item["name"])
                and (item.get("workflow_run") or {}).get("id")
            ):
                pending[aid] = item
        if len(items) < 100:
            break
        page += 1
    # Take the oldest live receipts first on cold start to avoid losing evidence.
    return sorted(pending.values(), key=lambda x: int(x["id"]))


def _proof(root, previous, books, issues):
    index, rows = github.previous(previous / "inventory.csv") if previous else ([], [])
    try:
        pending = _pending({x["artifact_id"] for x in index})
    except _FAILURES:
        pending = []
        issues.append("归档清单不可用，保留已有凭证")
    if len(pending) > _MAX_NEW:
        issues.append(f"待下次补采 {len(pending) - _MAX_NEW} 份归档")
    with ThreadPoolExecutor(max_workers=4) as pool:
        for item, evidence in pool.map(
            lambda a: _receipt(a, books), pending[:_MAX_NEW]
        ):
            index.append(item)
            rows.extend(evidence)
    failures = sum(
        r["status"] not in {"verified", "no_session_manifest", "outside_scope"}
        for r in index
    )
    if failures:
        issues.append(f"有 {failures} 份归档未通过核验，见凭证清单")
    if not rows:
        issues.append("未取得任何可核验的计划凭证")
    root.mkdir()
    atomic_write_text(
        root / "receipts.jsonl",
        "".join(json.dumps(row, allow_nan=False) + "\n" for row in rows),
    )
    atomic_write_csv(
        pd.DataFrame(index, columns=["artifact_id", "name", "status", "plans"]),
        root / "inventory.csv",
    )
    return len(rows)


def collect(output: Path, previous: Path | None = None) -> dict:
    """Use a fresh directory and optionally a trusted prior main run's proof directory."""
    if (
        os.environ.get("GITHUB_REPOSITORY") != github.REPO
        or os.environ.get("GITHUB_REF", "refs/heads/main") != "refs/heads/main"
    ):
        raise ValueError("仅支持本仓库 main")
    if previous and output.resolve().is_relative_to(previous.resolve()):
        raise ValueError("输出目录不可位于历史凭证内")
    expected = _as_of()
    roster = list(ledgers.ledger_inventory())
    books = {f".github/workflows/{w}": book for w, book, _, _ in roster}
    pins = {w: sha for w, _, sha in ledgers.runtime_pins()}
    if (
        not roster
        or any(len(set(column)) != len(roster) for column in zip(*roster))
        or any(not re.fullmatch(r"[\w.-]+[.]tar[.]gz", name) for *_, name in roster)
    ):
        raise ValueError("账本清单缺失或冲突")
    output.mkdir(parents=True, exist_ok=False)
    (output / "archives").mkdir()
    issues, hashes = [], {}
    for workflow, book, tag, name in roster:
        try:
            hashes[name] = _release(
                output / "archives", expected, book, tag, name, pins[workflow]
            )
        except (*_FAILURES, tarfile.TarError, EOFError) as exc:
            issues.append(f"{book} 账本缺失或核验失败（{type(exc).__name__}）")
    atomic_write_json(output / "release_sha256.json", hashes)
    count = _proof(output / "proof", previous, books, issues)
    summary = {
        "as_of": str(expected),
        "issues": issues,
        "complete": len(hashes) == len(roster),
        "books": len(hashes),
        "expected_books": len(roster),
        "receipts": count,
    }
    atomic_write_json(output / "collection.json", summary)
    return summary


def restore_proof(destination: Path) -> Path | None:
    """Only trust immutable proof files from earlier runs of this main-only workflow."""
    import hashlib
    import io

    run_id = int(os.environ["GITHUB_RUN_ID"])
    runs = json.loads(
        github.api("workflows/ab_review.yml/runs?branch=main&per_page=30")
    )
    for run in runs["workflow_runs"]:
        if (
            run["id"] >= run_id
            or run["status"] != "completed"
            or run["event"] not in {"schedule", "workflow_dispatch"}
            or run["head_branch"] != "main"
            or (run["head_repository"] or {}).get("full_name") != github.REPO
        ):
            continue
        index = json.loads(github.api(f"runs/{int(run['id'])}/artifacts?per_page=100"))
        candidates = [
            a
            for a in index["artifacts"]
            if not a["expired"]
            and re.fullmatch(f"ab-proof-{int(run['id'])}-[0-9]+", a["name"])
        ]
        if not candidates:
            continue
        a = max(candidates, key=lambda x: int(x["id"]))
        blob = github.api(f"artifacts/{int(a['id'])}/zip")
        if a["digest"] != "sha256:" + hashlib.sha256(blob).hexdigest():
            raise ValueError("corrupt proof archive")
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            if sorted(z.namelist()) != ["inventory.csv", "receipts.jsonl"]:
                raise ValueError("unexpected proof files")
            destination.mkdir()
            for name in z.namelist():
                atomic_write_text(destination / name, z.read(name).decode("utf-8"))
        return destination
    return None
