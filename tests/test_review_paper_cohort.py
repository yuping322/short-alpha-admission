from datetime import date
from types import SimpleNamespace
import io
import tarfile

import pandas as pd
import pytest

from scripts import review_paper_cohort as review
from short_alpha_admission.paper.main import _sizing_trace, _zero_signal_diagnostic
from short_alpha_admission_extensions.research.paper_review.evidence import Session


def test_unknown_rebalance_dates_and_recorded_reason():
    day = "2026-12-21"
    for freq in ["monthly", "30d"]:
        assert (
            _zero_signal_diagnostic(None, day, freq) == "no_current_trade_date_signal"
        )
        obs = pd.DataFrame({"trade_date": [day], "rebalance_due": [False]})
        assert _zero_signal_diagnostic(obs, day, freq) == f"rebalance_not_due:{freq}"


def test_pre_sizing_counts_require_immutable_artifact(tmp_path):
    day = "2026-12-21"
    signals = pd.DataFrame(
        dict(
            strategy_id="s",
            strategy_version="v1",
            signal_date=day,
            stock_code=["a", "b", "c"],
            signal_instance="close",
            side="long",
            score_raw=1,
            score=1,
            rank_pct=0.3,
            target_weight=0.3,
            hold_days=10,
            entry_model="next_open",
            known_at=day,
            decision_at=day,
        )
    )
    kept = signals.iloc[1:2].assign(target_weight=0.5)
    frame = _sizing_trace(signals, kept, {"a"}, 0.15)
    assert list(frame.sizing_status) == ["recent_stop", "kept", "removed_by_sizing"]
    assert frame.sized_target_weight.iloc[1] == 0.5
    assert signals.target_weight.eq(0.3).all()
    path = tmp_path / "x.tar"
    blob = frame.to_parquet(index=False)
    name = "pre_sizing_signals.parquet"
    with tarfile.open(path, "w") as tar:
        f = tarfile.TarInfo(f"sessions/trade_date={day}/{name}")
        f.size = len(blob)
        tar.addfile(f, io.BytesIO(blob))
    session = SimpleNamespace(
        meta={"trade_date": day, "artifacts": {name: review.digest(blob)}}
    )
    assert review.archived_counts(path, [session]) == ({}, {day: {("s", "v1"): 3}})
    session.meta["artifacts"][name] = "bad"
    with pytest.raises(ValueError, match="changed artifact"):
        review.archived_counts(path, [session])


@pytest.mark.parametrize("model,minute", [("next_open", 25), ("next_vwap", 30)])
def test_deadline_identity_and_frozen_removal(monkeypatch, model, minute):
    monkeypatch.setattr(
        review, "contract", lambda m: (SimpleNamespace(entry_model=model), None)
    )
    meta = dict(
        trade_date="2026-12-21",
        run_id="b",
        created_at="2026-12-21T19:00:00+08:00",
        code_revision="a" * 40,
        data_snapshot={"snapshot_sha256": "b" * 64},
        config_sha256="c" * 64,
        data_release_id="d" * 64,
        resolved_config={
            "allocations": [
                dict(strategy_id="s", version="v1", enabled=True, allocation=0.3)
            ]
        },
    )
    orders = pd.DataFrame(
        [
            dict(
                strategy_id="s",
                strategy_version="v1",
                signal_date=meta["trade_date"],
                entry_model=model,
                known_at=meta["created_at"],
                decision_at=meta["created_at"],
                planned_entry_date="2026-12-22",
            )
        ]
    )
    session = Session(
        meta, "digest", orders, *(pd.DataFrame() for _ in range(5)), scope="full"
    )

    def verdict(**kwargs):
        paths, rows = review.filter_plans([session], {}, latency_seconds=60, **kwargs)
        assert len(session.orders) == 1
        return len(paths[0].orders), rows[0]["timing"]

    assert verdict() == (0, "unverified")
    session.visible = pd.Timestamp(f"2026-12-22T09:{minute - 1}:00+08:00")
    assert verdict() == (0, "late")
    session.visible -= pd.Timedelta(seconds=1)
    assert verdict() == (1, "timing_only")
    assert verdict(exclude="restricted") == (0, "timing_only")
    session.meta.pop("data_release_id")
    assert verdict() == (0, "incomplete_identity")
    session.orders["strategy_version"] = "v2"
    with pytest.raises(ValueError, match="frozen contract"):
        verdict()


def test_windows_are_not_proof_of_independence():
    cutoff = date(2026, 12, 28)
    ev = {
        "research_period": ["2020-01-01", "2020-12-31"],
        "validation_period": ["2021-01-01", "2021-12-31"],
    }
    assert review.windows(ev, cutoff) == "missing"
    for start, end, label in [
        ("2022", "2023", "ordered_dates_only"),
        ("2021", "2023", "overlap"),
        ("2022", "2027", "unfinished"),
    ]:
        ev["lockbox_period"] = [start + "-01-01", end + "-01-01"]
        assert review.windows(ev, cutoff) == label
