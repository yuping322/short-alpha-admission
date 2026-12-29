"""Exercise publication against an isolated local bare origin."""

import json
from pathlib import Path
import subprocess

import pytest

from scripts import publish_ab_docs as publish

DAY = "2026-12-28"


def git(*args):
    return subprocess.check_output(["git", *args], text=True, timeout=30).strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    git("init", "--bare", "-b", "main", "origin.git")
    git("init", "-b", "main", "checkout")
    monkeypatch.chdir(tmp_path / "checkout")
    git("config", "user.name", "Tester")
    git("config", "user.email", "tester@example.org")
    git("remote", "add", "origin", str(tmp_path / "origin.git"))
    Path("docs/ab").mkdir(parents=True)
    Path("docs/ab/README.md").write_text("Manual", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "start")
    git("push", "origin", "main")
    return git("rev-parse", "HEAD")


def bundle(rev, group="daily", day=DAY, status="complete"):
    folder = Path("reports") / group
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{day}.json").write_text(
        json.dumps(dict(revision=rev, as_of=day, status=status)), encoding="utf-8"
    )
    (folder / f"{day}.md").write_text(f"{day} {status}", encoding="utf-8")
    return folder


def run(rev, **options):
    return publish.publish(Path("reports"), rev, **options)


def test_dry_run_push_rerun_preserves_checkout_and_user_changes(repo):
    Path("other").write_text("unrelated", encoding="utf-8")
    git("add", "other")
    bundle(repo)
    before = git("status", "--short")
    assert run(repo, dry_run=True) == repo
    assert git("rev-parse", "origin/main") == repo
    first = run(repo)
    assert first != repo and run(repo) == first
    assert git("rev-parse", "HEAD") == repo
    assert git("rev-parse", "origin/main") == first
    assert git("status", "--short") == before
    assert git("show", "origin/main:docs/ab/daily/latest.md") == DAY + " complete"
    assert git("diff", "--name-only", repo, first).splitlines() == [
        f"docs/ab/daily/{DAY}.json",
        f"docs/ab/daily/{DAY}.md",
        "docs/ab/daily/latest.md",
    ]


def test_same_day_upgrade_only_and_weekly_kept_separate(repo):
    bundle(repo, status="partial")
    first = run(repo)
    bundle(repo)
    second = run(repo)
    assert git("rev-parse", second + "^") == first
    bundle(repo, status="partial")
    bundle(repo, "weekly")
    third = run(repo)
    assert git("rev-parse", third + "^") == second
    assert git("show", "origin/main:docs/ab/daily/latest.md") == DAY + " complete"
    assert git("show", "origin/main:docs/ab/weekly/latest.md") == DAY + " complete"


def test_stale_date_rejected(repo):
    bundle(repo)
    first = run(repo)
    Path("reports").rename("past")
    bundle(repo, day="2026-12-27")
    with pytest.raises(ValueError, match="backwards"):
        run(repo)
    assert git("rev-parse", "origin/main") == first


def test_unrelated_concurrent_commit_cannot_be_overwritten(repo):
    bundle(repo)
    # Advance origin only. Simulate a report job still checked out at repo.
    tree = git("rev-parse", "HEAD^{tree}")
    Path("reporting.py").write_text("changed", encoding="utf-8")
    git("add", "reporting.py")
    new_tree = git("write-tree")
    assert new_tree != tree
    new_tip = git("commit-tree", new_tree, "-p", repo, "-m", "code change")
    git("push", "origin", new_tip + ":refs/heads/main")
    with pytest.raises(ValueError, match="controls changed"):
        run(repo)
    assert git("rev-parse", "origin/main") == new_tip


def test_tampered_payload_and_symlinks_rejected(repo):
    folder = bundle(repo)
    md = folder / f"{DAY}.md"
    latest = folder / "latest.md"
    latest.symlink_to(md.name)
    with pytest.raises(ValueError, match="unsafe"):
        run(repo)
    latest.unlink()
    latest.write_text("different", encoding="utf-8")
    with pytest.raises(ValueError, match="does not match"):
        run(repo)
    latest.unlink()
    bundle("0" * 40)
    with pytest.raises(ValueError, match="identity"):
        run(repo)
    bundle(repo)
    (folder.parent / "README.md").write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="unexpected"):
        run(repo)
    assert git("rev-parse", "origin/main") == repo


def test_symlink_in_remote_tree_rejected(repo):
    Path("docs/ab/weekly").symlink_to("..", target_is_directory=True)
    git("add", "docs")
    git("commit", "-m", "symlink")
    git("push", "origin", "main")
    rev = git("rev-parse", "HEAD")
    bundle(rev, "weekly")
    with pytest.raises(ValueError, match="file mode"):
        run(rev)


def test_concurrent_publication_between_fetch_and_push_retries(repo, monkeypatch):
    bundle(repo, "weekly")
    Path("reports").rename("parallel")
    bundle(repo)
    other = []
    original = publish._git

    def raced(*args, **kwargs):
        if args[0] == "push" and not other:
            with monkeypatch.context() as inner:
                inner.setattr(publish, "_git", original)
                other.append(publish.publish(Path("parallel"), repo))
        return original(*args, **kwargs)

    monkeypatch.setattr(publish, "_git", raced)
    commit = run(repo)
    assert git("rev-parse", commit + "^") == other[0]
    for group in ("weekly", "daily"):
        assert (
            git("show", f"origin/main:docs/ab/{group}/latest.md") == DAY + " complete"
        )
