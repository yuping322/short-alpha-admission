"""Recover historical publication bounds from immutable GitHub Actions artifacts."""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import re
from pathlib import Path
import subprocess
import zipfile

import pandas as pd

from short_alpha_admission.infrastructure.files import (
    atomic_write_csv,
    atomic_write_text,
)
from .evidence import local, PATTERN

REPO = "yuping322/short-alpha-admission"


def api(endpoint):
    return subprocess.run(
        ["gh", "api", f"repos/{REPO}/actions/{endpoint}"],
        check=True,
        capture_output=True,
        timeout=210,
    ).stdout


def snapshot(path):
    """Use the actual manifest and plan bytes, never infer the book from a slug."""
    manifests = []
    with zipfile.ZipFile(io.BytesIO(path)) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise ValueError("duplicate zip entry")
        for name in names:
            match = PATTERN.search(name)
            if not match or match.group(2) != "manifest.json":
                continue
            raw = archive.read(name)
            m = json.loads(raw)
            if m.get("status") != "COMPLETE" or m.get("trade_date") != match.group(1):
                raise ValueError("inconsistent manifest")
            scope = "full"
            for f in ("netted_orders.parquet", "planned_orders.parquet"):
                member = name.removesuffix("manifest.json") + f
                if (
                    f == "planned_orders.parquet"
                    and member not in names
                    and m.get("run_id") == "live_low_turnover_50w_v0139"
                ):
                    # 39 publishes the account orders and commits to leg bytes via
                    # the archived manifest. Local ingestion checks this hash too.
                    if not re.fullmatch(r"[0-9a-f]{64}", m["artifacts"][f]):
                        raise ValueError("missing allocation commitment")
                    scope = "net_with_allocation_digest"
                    continue
                content = archive.read(member)
                if hashlib.sha256(content).hexdigest() != m["artifacts"][f]:
                    raise ValueError("plan content mismatch")
            manifests.append(
                dict(
                    book=m["run_id"],
                    signal_date=m["trade_date"],
                    scope=scope,
                    plan_sha256=hashlib.sha256(raw).hexdigest(),
                    created_at=m["created_at"],
                )
            )
    return manifests


def verify(artifact, download=api):
    aid = int(artifact["id"])
    run = int(artifact["workflow_run"]["id"])
    blob = download(f"artifacts/{aid}/zip")
    digest = "sha256:" + hashlib.sha256(blob).hexdigest()
    if digest != artifact["digest"]:
        raise ValueError("archive digest mismatch")
    # Completion is an upper bound on publication even if the run was later retried.
    details = json.loads(download(f"runs/{run}"))
    if details["status"] != "completed" or details["id"] != run:
        raise ValueError("run incomplete")
    visible = max(local(details["updated_at"]), local(artifact["updated_at"]))
    rows = snapshot(blob)
    for r in rows:
        if visible < local(r.pop("created_at")):
            raise ValueError("inverted timestamps")
        r.update(
            visible_at=visible.isoformat(),
            artifact_sha256=digest,
            source=f"https://github.com/{REPO}/actions/runs/{run}/artifacts/{aid}",
        )
    return rows


def collect(a):
    for attempt in range(2):
        try:
            rows = verify(a)
            return rows, "verified" if rows else "no_session_manifest"
        except (
            KeyError,
            ValueError,
            subprocess.SubprocessError,
            zipfile.BadZipFile,
        ) as exc:
            error = type(exc).__name__
            if isinstance(exc, ValueError):
                error = str(exc)
    return [], error


def previous(inventory):
    """Keep historical receipts even after Actions expires the corresponding zip."""
    frame = pd.read_csv(inventory)
    valid = frame[frame.status.isin(["verified", "no_session_manifest"])]
    if frame.artifact_id.duplicated().any():
        raise ValueError("duplicate inventory id")
    rows = [
        json.loads(line)
        for line in inventory.with_name("receipts.jsonl").read_text().splitlines()
        if line.strip()
    ]
    counts = Counter(int(r["source"].rsplit("/", 1)[1]) for r in rows)
    if counts != Counter(dict(zip(valid.artifact_id, valid.plans, strict=True))):
        raise ValueError("receipt count differs from inventory")
    for row in rows:
        row.setdefault("scope", "full")
    return valid.to_dict("records"), rows


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument(
        "--since", required=True, help="earliest UTC artifact date YYYY-MM-DD"
    )
    p.add_argument(
        "--previous", type=Path, help="earlier successful artifact inventory"
    )
    args = p.parse_args(argv)
    floor = local(args.since + "T00:00:00Z")
    index, evidence = previous(args.previous) if args.previous else ([], [])
    old = {r["artifact_id"] for r in index}
    pending = {}
    page = 1
    while True:
        items = json.loads(api(f"artifacts?per_page=100&page={page}"))["artifacts"]
        for a in items:
            if (
                a["name"].startswith("daily-paper-")
                and not a["expired"]
                and local(a["updated_at"]) >= floor
                and a["id"] not in old
            ):
                pending[a["id"]] = a
        if len(items) < 100 or all(local(x["created_at"]) < floor for x in items):
            break
        page += 1
    dest = args.output
    dest.mkdir(exist_ok=False, parents=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for a, (rows, status) in zip(
            pending.values(), pool.map(collect, pending.values()), strict=True
        ):
            index.append(
                dict(
                    artifact_id=a["id"], name=a["name"], status=status, plans=len(rows)
                )
            )
            evidence.extend(rows)
    atomic_write_text(
        dest / "receipts.jsonl",
        "".join(json.dumps(x, allow_nan=False) + "\n" for x in evidence),
    )
    atomic_write_csv(
        pd.DataFrame(index, columns=["artifact_id", "name", "status", "plans"]),
        dest / "inventory.csv",
    )
    print(f"{len(evidence)} receipts from {len(index)} artifacts")
    if any(r["status"] not in {"verified", "no_session_manifest"} for r in index):
        raise SystemExit("incomplete download, inspect inventory.csv")


if __name__ == "__main__":
    main()
