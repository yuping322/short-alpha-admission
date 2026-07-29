from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

from ops import candidate_review


def test_candidate_review_writes_trial_census_and_honest_pbo_status(tmp_path: Path, monkeypatch) -> None:
    profile = tmp_path / "profile.yaml"
    profile.write_text("unused", encoding="utf-8")
    monkeypatch.setattr(candidate_review, "load_config", lambda _: SimpleNamespace(allocations=(
        SimpleNamespace(strategy_id="alpha", run_state="SHADOW"),
    )))
    monkeypatch.setattr(candidate_review, "_metadata", lambda _: ("Core", "test", "factor_research"))
    session = tmp_path / "book_alpha" / "sessions" / "trade_date=2026-07-28"
    session.mkdir(parents=True)
    (session / "manifest.json").write_text(json.dumps({"status": "COMPLETE"}), encoding="utf-8")
    pd.DataFrame([{"net_return": 0.01}]).to_parquet(session / "daily_pnl.parquet", index=False)
    pd.DataFrame([{"stock_code": "sh.600000", "target_weight": 1.0}]).to_parquet(session / "signals.parquet", index=False)
    destination = candidate_review.build_candidate_review(tmp_path, "book", profile, "2026-07-28", destination=tmp_path / "review")
    row = pd.read_csv(destination / "candidate_review.csv").iloc[0]
    assert row["evaluation_mode"] == "factor_research"
    assert row["pbo_status"] == "INSUFFICIENT_HISTORY"
    assert row["role_review_metric"] == "standalone_return"
    manifest = json.loads((destination / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["trial_census"]["configured_trials"] == 1
