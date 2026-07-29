from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

from ops import candidate_portfolio


def _session(root: Path, prefix: str, strategy: str, date: str, *, release: str = "release", contract: str = "contract") -> None:
    session = root / f"{prefix}_{strategy}" / "sessions" / f"trade_date={date}"
    session.mkdir(parents=True)
    (session / "manifest.json").write_text(json.dumps({
        "status": "COMPLETE", "data_release_id": release, "computation_contract_hash": contract,
        "history_start": "2021-01-01",
    }), encoding="utf-8")
    pd.DataFrame([{"strategy_id": strategy, "requested_notional": 100, "filled_notional": 50}]).to_parquet(session / "fills.parquet", index=False)
    pd.DataFrame([{"strategy_id": strategy, "stock_code": "sh.600000", "weight": 0.1}]).to_parquet(session / "holdings.parquet", index=False)
    pd.DataFrame([{"strategy_id": strategy, "portfolio_contribution": 0.001}]).to_parquet(session / "daily_pnl.parquet", index=False)


def test_candidate_portfolio_aggregates_active_shards_and_checks_contracts(tmp_path: Path, monkeypatch) -> None:
    profile = tmp_path / "profile.yaml"
    profile.write_text("unused", encoding="utf-8")
    monkeypatch.setattr(candidate_portfolio, "load_config", lambda _: SimpleNamespace(allocations=(
        SimpleNamespace(strategy_id="a", participates_in_portfolio=True),
        SimpleNamespace(strategy_id="b", participates_in_portfolio=True),
        SimpleNamespace(strategy_id="shadow", participates_in_portfolio=False),
    )))
    _session(tmp_path, "book", "a", "2026-07-28")
    _session(tmp_path, "book", "b", "2026-07-28")
    destination = candidate_portfolio.build_candidate_portfolio(tmp_path, "book", profile, "2026-07-28", destination=tmp_path / "portfolio")
    manifest = json.loads((destination / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "COMPLETE"
    assert pd.read_parquet(destination / "portfolio_daily_pnl.parquet").loc[0, "net_return"] == 0.002
    assert len(pd.read_parquet(destination / "holdings.parquet")) == 1


def test_candidate_portfolio_rejects_mixed_data_releases(tmp_path: Path, monkeypatch) -> None:
    profile = tmp_path / "profile.yaml"
    profile.write_text("unused", encoding="utf-8")
    monkeypatch.setattr(candidate_portfolio, "load_config", lambda _: SimpleNamespace(allocations=(
        SimpleNamespace(strategy_id="a", participates_in_portfolio=True),
        SimpleNamespace(strategy_id="b", participates_in_portfolio=True),
    )))
    _session(tmp_path, "book", "a", "2026-07-28", release="one")
    _session(tmp_path, "book", "b", "2026-07-28", release="two")
    destination = candidate_portfolio.build_candidate_portfolio(tmp_path, "book", profile, "2026-07-28", destination=tmp_path / "portfolio")
    manifest = json.loads((destination / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "PARTIAL"
    assert "inconsistent_data_release_id" in manifest["errors"]
