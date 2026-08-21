from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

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
    monkeypatch.setattr(candidate_portfolio, "load_config", lambda _, **_kwargs: SimpleNamespace(allocations=(
        SimpleNamespace(strategy_id="a", participates_in_portfolio=True, allocation=1.0),
        SimpleNamespace(strategy_id="b", participates_in_portfolio=True, allocation=1.0),
        SimpleNamespace(strategy_id="shadow", participates_in_portfolio=False, allocation=0.0),
    )))
    _session(tmp_path, "book", "a", "2026-07-28")
    _session(tmp_path, "book", "b", "2026-07-28")
    destination = candidate_portfolio.build_candidate_portfolio(tmp_path, "book", profile, "2026-07-28", project_root=tmp_path, destination=tmp_path / "portfolio")
    manifest = json.loads((destination / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "COMPLETE"
    assert pd.read_parquet(destination / "portfolio_daily_pnl.parquet").loc[0, "net_return"] == 0.002
    assert len(pd.read_parquet(destination / "holdings.parquet")) == 1


def test_candidate_portfolio_accepts_shadow_only_roster(tmp_path: Path, monkeypatch) -> None:
    profile = tmp_path / "profile.yaml"
    profile.write_text("unused", encoding="utf-8")
    monkeypatch.setattr(candidate_portfolio, "load_config", lambda _, **_kwargs: SimpleNamespace(allocations=(
        SimpleNamespace(strategy_id="shadow", participates_in_portfolio=False, allocation=0.0),
    )))

    destination = candidate_portfolio.build_candidate_portfolio(
        tmp_path, "book", profile, "2026-07-28",
        project_root=tmp_path, destination=tmp_path / "portfolio",
    )

    manifest = json.loads((destination / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "COMPLETE"
    assert manifest["errors"] == []
    assert manifest["active_strategy_ids"] == []
    assert pd.read_parquet(destination / "portfolio_daily_pnl.parquet").loc[0, "net_return"] == 0.0


def test_candidate_portfolio_rejects_mixed_data_releases(tmp_path: Path, monkeypatch) -> None:
    profile = tmp_path / "profile.yaml"
    profile.write_text("unused", encoding="utf-8")
    monkeypatch.setattr(candidate_portfolio, "load_config", lambda _, **_kwargs: SimpleNamespace(allocations=(
        SimpleNamespace(strategy_id="a", participates_in_portfolio=True, allocation=1.0),
        SimpleNamespace(strategy_id="b", participates_in_portfolio=True, allocation=1.0),
    )))
    _session(tmp_path, "book", "a", "2026-07-28", release="one")
    _session(tmp_path, "book", "b", "2026-07-28", release="two")
    destination = candidate_portfolio.build_candidate_portfolio(tmp_path, "book", profile, "2026-07-28", project_root=tmp_path, destination=tmp_path / "portfolio")
    manifest = json.loads((destination / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "PARTIAL"
    assert "inconsistent_data_release_id" in manifest["errors"]


def test_candidate_portfolio_scales_holdings_by_active_allocation(tmp_path: Path, monkeypatch) -> None:
    profile = tmp_path / "profile.yaml"
    profile.write_text("unused", encoding="utf-8")
    monkeypatch.setattr(candidate_portfolio, "load_config", lambda _, **_kwargs: SimpleNamespace(allocations=(
        SimpleNamespace(strategy_id="a", participates_in_portfolio=True, allocation=0.25),
        SimpleNamespace(strategy_id="b", participates_in_portfolio=True, allocation=0.10),
    )))
    _session(tmp_path, "book", "a", "2026-07-28")
    _session(tmp_path, "book", "b", "2026-07-28")
    destination = candidate_portfolio.build_candidate_portfolio(tmp_path, "book", profile, "2026-07-28", project_root=tmp_path, destination=tmp_path / "portfolio")
    holding = pd.read_parquet(destination / "holdings.parquet").iloc[0]
    assert holding["weight"] == 0.035
    sleeve = pd.read_parquet(destination / "holdings_by_strategy.parquet")
    assert sleeve["weight"].tolist() == [0.1, 0.1]
    assert sleeve["portfolio_weight"].tolist() == pytest.approx([0.025, 0.01])


def test_candidate_portfolio_recovers_a_partial_same_date_attempt(tmp_path: Path, monkeypatch) -> None:
    profile = tmp_path / "profile.yaml"
    profile.write_text("unused", encoding="utf-8")
    monkeypatch.setattr(candidate_portfolio, "load_config", lambda _, **_kwargs: SimpleNamespace(allocations=(
        SimpleNamespace(strategy_id="a", participates_in_portfolio=True, allocation=1.0),
        SimpleNamespace(strategy_id="b", participates_in_portfolio=True, allocation=1.0),
    )))
    _session(tmp_path, "book", "a", "2026-07-28", release="one")
    _session(tmp_path, "book", "b", "2026-07-28", release="two")
    destination = tmp_path / "portfolio"
    first = candidate_portfolio.build_candidate_portfolio(tmp_path, "book", profile, "2026-07-28", project_root=tmp_path, destination=destination)
    assert json.loads((first / "manifest.json").read_text(encoding="utf-8"))["status"] == "PARTIAL"
    manifest_path = tmp_path / "book_b" / "sessions" / "trade_date=2026-07-28" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["data_release_id"] = "one"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    second = candidate_portfolio.build_candidate_portfolio(tmp_path, "book", profile, "2026-07-28", project_root=tmp_path, destination=destination)
    assert second == destination
    assert json.loads((second / "manifest.json").read_text(encoding="utf-8"))["status"] == "COMPLETE"
    assert list((tmp_path / ".superseded_candidate_portfolios").glob("portfolio.*"))
