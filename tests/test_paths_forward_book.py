from __future__ import annotations

from pathlib import Path

import pytest

from short_alpha_admission.paper.book import init_book, require_book
import short_alpha_admission.paper.book as paper_book
from short_alpha_admission.infrastructure.paths import (
    canonical_output_root,
    resolve_output_root,
    resolve_project_path,
)


EXECUTION = {"one_way_cost": 0.0015, "paper_slippage_bps": 5.0, "capital_base_cny": 10_000_000.0,
             "min_amount_cny": 20_000_000.0, "max_open_gap": 0.07, "participation_rate": 0.02}


@pytest.fixture
def fake_alpha_card(monkeypatch):
    monkeypatch.setattr(
        paper_book, "strategy_card_hashes",
        lambda _project, _ids: {"alpha": "card-v1"},
    )
    monkeypatch.setattr(
        paper_book, "strategy_plugin_hashes",
        lambda _project, _ids: {"alpha": "plugin-v1"},
    )


def test_relative_output_paths_are_project_relative(tmp_path: Path) -> None:
    project = tmp_path / "short_alpha_admission"
    project.mkdir()
    assert canonical_output_root(project) == project / "var" / "short_alpha_review"
    assert resolve_output_root(project, "var/short_alpha_review/runs") == project / "var" / "short_alpha_review" / "runs"
    assert resolve_project_path(project, "profiles/paper.yaml") == project / "profiles" / "paper.yaml"


def test_forward_book_must_be_frozen_and_profile_cannot_change(tmp_path: Path, fake_alpha_card) -> None:
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    profile = tmp_path / "profile.yaml"
    profile.write_text("strategies: []\n", encoding="utf-8")
    book = tmp_path / "book"
    with pytest.raises(RuntimeError, match="requires a frozen book"):
        require_book(book, project_root=project, profile_path=profile, strategy_ids=["alpha"], require_forward=True)
    init_book(
        book, project_root=project, profile_path=profile, strategy_ids=["alpha"],
        book_kind="FORWARD", first_eligible_trade_date="2026-07-20", history_start="2021-01-01", execution_contract=EXECUTION,
    )
    assert require_book(book, project_root=project, profile_path=profile, strategy_ids=["alpha"], require_forward=True)["book_kind"] == "FORWARD"
    profile.write_text("strategies: [changed]\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="profile changed"):
        require_book(book, project_root=project, profile_path=profile, strategy_ids=["alpha"], require_forward=True)


def test_forward_book_identity_uses_installed_package_not_checkout_source(tmp_path: Path, fake_alpha_card) -> None:
    project = tmp_path / "project"
    source = project / "src"
    source.mkdir(parents=True)
    paper = source / "short_alpha_admission" / "paper"
    paper.mkdir(parents=True)
    (paper / "main.py").write_text("VERSION = 1\n", encoding="utf-8")
    profile = tmp_path / "profile.yaml"
    profile.write_text("strategies: []\n", encoding="utf-8")
    book = tmp_path / "book"
    init_book(book, project_root=project, profile_path=profile, strategy_ids=["alpha"],
              book_kind="FORWARD", first_eligible_trade_date="2026-07-20", history_start="2021-01-01", execution_contract=EXECUTION)
    (paper / "main.py").write_text("VERSION = 2\n", encoding="utf-8")
    assert require_book(
        book, project_root=project, profile_path=profile,
        strategy_ids=["alpha"], require_forward=True,
    )["book_kind"] == "FORWARD"


def test_forward_book_rejects_activation_policy_change(tmp_path: Path, fake_alpha_card) -> None:
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    profile = tmp_path / "profile.yaml"
    profile.write_text("strategies: []\n", encoding="utf-8")
    policy = tmp_path / "policy.yaml"
    policy.write_text("policy_version: p1\n", encoding="utf-8")
    book = tmp_path / "book"
    init_book(book, project_root=project, profile_path=profile, strategy_ids=["alpha"],
              book_kind="FORWARD", first_eligible_trade_date="2026-07-20", history_start="2021-01-01", activation_policy_path=policy, execution_contract=EXECUTION)
    policy.write_text("policy_version: p2\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="activation policy changed"):
        require_book(book, project_root=project, profile_path=profile, strategy_ids=["alpha"],
                     require_forward=True, activation_policy_path=policy)


def test_forward_book_rejects_strategy_card_change(tmp_path: Path, monkeypatch) -> None:
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    profile = tmp_path / "profile.yaml"
    profile.write_text("strategies: []\n", encoding="utf-8")
    current = {"sha": "card-v1"}
    monkeypatch.setattr(
        paper_book, "strategy_card_hashes",
        lambda _project, _ids: {"alpha": current["sha"]},
    )
    monkeypatch.setattr(
        paper_book, "strategy_plugin_hashes",
        lambda _project, _ids: {"alpha": "plugin-v1"},
    )
    book = tmp_path / "book"
    init_book(book, project_root=project, profile_path=profile, strategy_ids=["alpha"],
              book_kind="FORWARD", first_eligible_trade_date="2026-07-20", history_start="2021-01-01", execution_contract=EXECUTION)
    current["sha"] = "card-v2"
    with pytest.raises(RuntimeError, match="strategy card changed"):
        require_book(book, project_root=project, profile_path=profile,
                     strategy_ids=["alpha"], require_forward=True)


def test_forward_book_rejects_strategy_plugin_source_change(tmp_path: Path, monkeypatch) -> None:
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    profile = tmp_path / "profile.yaml"
    profile.write_text("strategies: []\n", encoding="utf-8")
    current = {"sha": "plugin-v1"}
    monkeypatch.setattr(
        paper_book, "strategy_card_hashes",
        lambda _project, _ids: {"alpha": "card-v1"},
    )
    monkeypatch.setattr(
        paper_book, "strategy_plugin_hashes",
        lambda _project, _ids: {"alpha": current["sha"]},
    )
    book = tmp_path / "book"
    init_book(
        book, project_root=project, profile_path=profile, strategy_ids=["alpha"],
        book_kind="FORWARD", first_eligible_trade_date="2026-07-20",
        history_start="2021-01-01", execution_contract=EXECUTION,
    )
    current["sha"] = "plugin-v2"
    with pytest.raises(RuntimeError, match="strategy plugin source changed"):
        require_book(
            book, project_root=project, profile_path=profile,
            strategy_ids=["alpha"], require_forward=True,
        )


def test_forward_book_freezes_execution_contract(tmp_path: Path, fake_alpha_card) -> None:
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    profile = tmp_path / "profile.yaml"
    profile.write_text("strategies: []\n", encoding="utf-8")
    book = tmp_path / "book"
    init_book(book, project_root=project, profile_path=profile, strategy_ids=["alpha"],
              book_kind="FORWARD", first_eligible_trade_date="2026-07-20", history_start="2021-01-01", execution_contract=EXECUTION)
    payload = require_book(book, project_root=project, profile_path=profile, strategy_ids=["alpha"], require_forward=True)
    assert payload["execution_contract"] == EXECUTION
