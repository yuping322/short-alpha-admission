from datetime import date
import hashlib
import io
import json
from pathlib import Path
import zipfile

import pandas as pd
import pytest
import yaml

from scripts import run_ab_cycle as cycle
from short_alpha_admission_extensions.research.ab_review import brief, collect


def sample(day="2026-12-28"):
    row = dict(
        netted=True,
        clock="timing_only",
        errors=0,
        buys=1,
        sells=0,
        rejected=3,
        sessions=2,
        restricted=0,
        pending=4,
        revision="b" * 40,
        policy="a" * 64,
    )
    base = dict(as_of=day, revision="a" * 40, method=brief.METHOD, run="")
    data = dict(
        books={"live_pure_equity_v0140": row},
        trace=1,
        strategies=1,
        seats=1,
        plans={"timing_only": 1},
        collection_issues=0,
    )
    return base, data


def test_paired_history_freezes_anchor_and_uses_new_days_only():
    frame = pd.DataFrame(
        dict(
            trade_date=["2026-12-24", "2026-12-25", "2026-12-28"],
            net=[0.5, 0.1, -0.1],
            control_net=[-0.5, 0, 0],
        )
    )
    book = dict(revision="1", policy="a")
    effect = brief.paired_followup(frame.iloc[:1], book, None, None, None)
    args = frame, book, book, effect, "2026-12-24"
    actual = brief.paired_followup(*args)
    assert actual["new_delta"] == -1 and actual["new_days"] == 2
    assert (
        brief.paired_followup(frame, dict(book, policy="b"), *args[2:])["stop"]
        == "version"
    )
    frame.loc[0, "control_net"] = 0
    assert brief.paired_followup(*args)["stop"] == "history"
    with pytest.raises(ValueError):
        brief.paired_followup(pd.concat([frame, frame]), *args[1:])


def test_prior_requires_closed_comparable_interval(tmp_path):
    base, data = sample()

    def save(day, **kw):
        (tmp_path / (day + ".json")).write_text(
            json.dumps(dict(brief.daily(base, data), as_of=day, **kw))
        )

    save("2026-12-28")
    save("2026-12-21", status="partial")
    save("2026-12-18")
    save("2026-11-27")
    assert brief.prior(tmp_path, base, 7)["as_of"] == "2026-12-18"
    assert brief.prior(tmp_path, base, 30)["as_of"] == "2026-11-27"
    assert not brief.prior(tmp_path, dict(base, limits="supplied"), 7)
    save("2026-12-21", method="ab-0")
    assert not brief.prior(tmp_path, base, 7)
    assert not brief.prior(tmp_path, base, 90)


def test_bad_history_date_and_unsafe_label_rejected(tmp_path):
    (tmp_path / "2026-12-21.json").write_text('{"as_of":"2026-12-15"}')
    with pytest.raises(ValueError, match="date mismatch"):
        brief.prior(tmp_path, sample()[0], 7)
    with pytest.raises(ValueError, match="identifier"):
        brief.label("A|[inject](bad)")


def test_weekly_feedback_suppresses_changed_comparison(tmp_path):
    base, data = sample()
    a = brief.daily(base, data)
    m = dict(blocked=0, trace=1, missing42=0, sells=1, trend=1, panels=27)
    b = dict(
        base,
        status="complete",
        books=data["books"],
        metrics=m,
        seats=1,
        limits="supplied",
    )
    old = dict(b, as_of="2026-12-21", watch={"exit": 0, "panel": 27})
    path = tmp_path / "2026-12-21.json"
    path.write_text(json.dumps(old))
    content = "".join(brief.followup(b, a, tmp_path))
    assert (
        "达到复核条件" in content and "未改善" in content and "exit" not in b["watch"]
    )
    b["books"]["live_pure_equity_v0140"]["policy"] = "different"
    content = "".join(brief.followup(b, a, tmp_path))
    assert "口径变化" in content and "达到复核条件" not in content


def test_partial_weekly_preserves_daily_without_exposing_provider_message(
    tmp_path, monkeypatch, capsys
):
    base, data = sample()
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(cycle, "inspect", lambda *_: (data, [], None, None, {}))

    def unavailable(*args):
        raise ValueError("unsafe payload")

    monkeypatch.setattr(cycle, "replay", unavailable)
    work = tmp_path / "run"
    assert cycle.cycle(
        work,
        weekly=True,
        history=tmp_path / "past",
        snapshot=tmp_path / "input",
        day=date.fromisoformat(base["as_of"]),
        market=tmp_path / "market",
    )
    assert "unsafe" not in capsys.readouterr().out
    assert json.loads((work / "outcome.json").read_text()) == {
        "daily": "complete",
        "weekly": "partial",
    }
    for group in ["daily", "weekly"]:
        folder = work / "docs" / group
        text = (folder / "latest.md").read_text()
        assert "unsafe" not in text and text == (folder / "2026-12-28.md").read_text()
    assert "暂停" in text and "收益差" not in text


def test_missing_or_changed_snapshot_does_not_publish(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    root = tmp_path / "input"
    root.mkdir()
    with pytest.raises(ValueError, match="isolated"):
        cycle.cycle(
            root / "work",
            weekly=False,
            snapshot=root,
            history=tmp_path / "past",
            day=date.today(),
        )
    with pytest.raises(FileNotFoundError):
        cycle.cycle(
            tmp_path / "run",
            weekly=False,
            snapshot=root,
            history=tmp_path / "past",
            day=date.today(),
        )
    assert not (tmp_path / "run/docs").exists()
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert cycle.cycle(
        tmp_path / "hosted",
        weekly=False,
        snapshot=root,
        history=tmp_path / "past",
        day=date.today(),
    )
    assert not (tmp_path / "hosted/docs").exists()
    p = root / "receipt"
    p.write_text("modified")
    with pytest.raises(ValueError, match="changed"):
        cycle.check_bindings({p: "a" * 64})


def test_restore_previous_proof_verifies_digest_and_main_run(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "1200")
    trusted = dict(
        id=1180,
        status="completed",
        event="schedule",
        head_branch="main",
        head_repository={"full_name": collect.github.REPO},
    )
    blob = io.BytesIO()
    with zipfile.ZipFile(blob, "w") as z:
        z.writestr("receipts.jsonl", "")
        z.writestr("inventory.csv", "artifact_id,name,status,plans\n")
    asset = dict(
        id=10,
        name="ab-proof-1180-1",
        expired=False,
        digest="sha256:" + hashlib.sha256(blob.getvalue()).hexdigest(),
    )

    def api(path):
        if path.startswith("workflows/"):
            return json.dumps(
                {
                    "workflow_runs": [
                        dict(trusted, id=1190, event="pull_request"),
                        trusted,
                    ]
                }
            )
        if path.startswith("runs/1180/"):
            return json.dumps({"artifacts": [asset]})
        assert path == "artifacts/10/zip"
        return blob.getvalue()

    monkeypatch.setattr(collect.github, "api", api)
    target = collect.restore_proof(tmp_path / "previous")
    assert (target / "inventory.csv").is_file()
    asset["digest"] = "bad"
    with pytest.raises(ValueError, match="corrupt"):
        collect.restore_proof(tmp_path / "other")


def test_isolated_schedule_and_publication_permissions():
    flow = yaml.safe_load(
        (Path(__file__).parents[1] / ".github/workflows/ab_review.yml").read_text()
    )
    on = flow.get("on", flow.get(True))
    assert set(on) == {"schedule", "workflow_dispatch"}
    assert {v["cron"] for v in on["schedule"]} == {"17 3 * * 2-5", "17 3 * * 6"}
    jobs = flow["jobs"]
    assert jobs["analyze"]["permissions"] == {"actions": "read", "contents": "read"}
    assert jobs["publish"]["permissions"]["contents"] == "write"
    assert "secrets." not in str(jobs["publish"])
    uploads = [
        s["with"]["path"]
        for s in jobs["analyze"]["steps"]
        if "upload-artifact" in s.get("uses", "")
    ]
    assert len(uploads) == 2 and all(
        x.endswith("/docs/")
        or all(n.endswith(("receipts.jsonl", "inventory.csv")) for n in x.splitlines())
        for x in uploads
    )
