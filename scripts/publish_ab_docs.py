"""Publish only validated A/B summaries from the matching main workflow revision.

The read-only job supplies files, never code. Build the new tree from origin/main
with a private index. Neither the runner's checkout nor its index is committed.
"""

from __future__ import annotations

import argparse
from datetime import date
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


PREFIX = "docs/ab/"
DATED = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})\.(md|json)")
GENERATED = re.compile(r"docs/ab/(daily|weekly)/(latest\.md|" + DATED.pattern + ")")
BOT = "github-actions[bot]"


def _git(*args, data=None, index=None) -> bytes:
    env = os.environ.copy()
    if index:
        env["GIT_INDEX_FILE"] = str(index)
    for role in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{role}_NAME"] = BOT
        env[f"GIT_{role}_EMAIL"] = f"41898282+{BOT}@users.noreply.github.com"
    return subprocess.check_output(["git", *args], input=data, timeout=120, env=env)


def _sha(*args, **kwargs) -> str:
    return _git(*args, **kwargs).decode("ascii").strip()


def _read(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 2_000_000:
        raise ValueError("unsafe report file")
    blob = path.read_bytes()
    if not blob.decode("utf-8").strip() or b"\0" in blob:
        raise ValueError("empty or binary report")
    return blob


def _reports(source: Path, revision: str) -> dict[str, dict[str, bytes]]:
    if source.is_symlink() or not source.is_dir():
        raise ValueError("unsafe report directory")
    reports = {}
    days = set()
    for group in source.iterdir():
        if (
            group.name not in ("daily", "weekly")
            or group.is_symlink()
            or not group.is_dir()
        ):
            raise ValueError("unexpected report directory")
        files = {}
        for path in group.iterdir():
            match = DATED.fullmatch(path.name)
            if match:
                days.add(date.fromisoformat(match[1]).isoformat())
                if len(days) != 1:
                    raise ValueError("expected a single report date")
            elif path.name != "latest.md":
                raise ValueError("unexpected report path")
            files[path.name] = _read(path)
        if len(days) != 1:
            raise ValueError("expected a single report date")
        day = next(iter(days))
        if not {day + ".json", day + ".md"} <= files.keys():
            raise ValueError("expected paired Markdown and JSON")
        if files.setdefault("latest.md", files[day + ".md"]) != files[day + ".md"]:
            raise ValueError("latest report does not match dated report")
        record = json.loads(files[day + ".json"])
        if (
            not isinstance(record, dict)
            or record.get("as_of") != day
            or record.get("revision") != revision
            or record.get("status") not in ("complete", "partial")
        ):
            raise ValueError("invalid report identity or status")
        reports[group.name] = files
    if not reports:
        raise ValueError("no reports")
    return reports


def _sync(revision: str) -> tuple[str, set[str]]:
    _git("fetch", "--no-tags", "origin", "refs/heads/main:refs/remotes/origin/main")
    tip = _sha("rev-parse", "refs/remotes/origin/main")
    if _sha("merge-base", revision, tip) != revision:
        raise ValueError("workflow revision is not on main")
    changed = set(
        _git("diff", "--no-renames", "--name-only", "-z", revision, tip)
        .decode()
        .split("\0")
    ) - {""}
    if any(not GENERATED.fullmatch(path) for path in changed):
        raise ValueError("source or controls changed on main, rerun on latest main")
    return tip, changed


def _updates(tip, changed, reports):
    tree = {}
    for entry in _git("ls-tree", "-rtz", tip, "--", PREFIX.rstrip("/")).split(b"\0"):
        if not entry:
            continue
        header, path = entry.decode().split("\t", 1)
        mode, _, oid = header.split()
        if mode not in {"100644", "040000"}:
            raise ValueError("unexpected file mode in report tree")
        if (
            path in {"docs", "docs/ab", "docs/ab/daily", "docs/ab/weekly"}
            and mode != "040000"
        ):
            raise ValueError("report parent is not a directory")
        if GENERATED.fullmatch(path):
            if mode != "100644":
                raise ValueError("report path occupied by directory")
            tree[path] = oid
    updates = {}
    for group, files in reports.items():
        prefix = f"{PREFIX}{group}/"
        name = next(k for k in files if k.endswith(".json"))
        day = name[:-5]
        if any(
            p.startswith(prefix)
            and p != prefix + "latest.md"
            and p[len(prefix) : len(prefix) + 10] > day
            for p in tree
        ):
            raise ValueError("refusing to move latest report backwards")
        new = json.loads(files[name])
        old = tree.get(prefix + name)
        if old:
            existing = json.loads(_git("cat-file", "blob", old))
            old_status = existing["status"]
            # A rerun or holiday alone does not create an extra documentation commit.
            if "method" in new and all(k in existing for k in ("method", "as_of")):
                transient = {"run", "revision"}
                if {k: v for k, v in existing.items() if k not in transient} == {
                    k: v for k, v in new.items() if k not in transient
                }:
                    print(f"Unchanged {group} report for {day}")
                    continue
            if old_status == "complete" and new["status"] == "partial":
                print(f"Keeping complete {group} report for {day}")
                continue
            if (
                any(prefix + f in changed for f in files)
                and old_status == new["status"]
            ):
                # A concurrent publication from the same snapshot may finish first.
                if any(
                    tree.get(prefix + k) != _sha("hash-object", "--stdin", data=v)
                    for k, v in files.items()
                ):
                    raise ValueError("same-day report changed on main, rerun")
        updates.update({prefix + k: v for k, v in files.items()})
    return updates


def publish(source: Path, revision: str, *, dry_run: bool = False) -> str:
    if (
        not re.fullmatch("[a-f0-9]{40}", revision)
        or _sha("rev-parse", "HEAD") != revision
    ):
        raise ValueError("revision must match the analysis checkout")
    reports = _reports(source, revision)
    for attempt in range(3):
        tip, changed = _sync(revision)
        updates = _updates(tip, changed, reports)
        with tempfile.TemporaryDirectory() as tmp:
            index = Path(tmp) / "index"
            _git("read-tree", tip, index=index)
            for path, content in updates.items():
                oid = _sha("hash-object", "-w", "--stdin", data=content)
                _git(
                    "update-index",
                    "--add",
                    "--cacheinfo",
                    "100644",
                    oid,
                    path,
                    index=index,
                )
            tree = _sha("write-tree", index=index)
        if tree == _sha("rev-parse", tip + "^{tree}"):
            print("No report changes")
            return tip
        if dry_run:
            print("Would publish", *sorted(updates))
            return tip
        commit = _sha(
            "commit-tree", tree, "-p", tip, "-m", "Publish SAA A/B review summaries"
        )
        try:
            _git("push", "origin", commit + ":refs/heads/main")
        except subprocess.CalledProcessError:
            if attempt == 2 or _git(
                "ls-remote", "origin", "refs/heads/main"
            ).startswith(tip.encode()):
                raise
            continue
        remote = _git("ls-remote", "origin", "refs/heads/main").split()[0].decode()
        if remote != commit:
            _git("fetch", "--no-tags", "origin", "main")
            _git("merge-base", "--is-ancestor", commit, "FETCH_HEAD")
        print("Published", commit)
        return commit
    raise RuntimeError("unreachable")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    publish(args.source, args.revision, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
