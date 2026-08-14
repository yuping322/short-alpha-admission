import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from ops import candidate_index


def _make_book(root: Path, prefix: str, strategy: str, date: str, run_state: str, *, lot: bool = False) -> None:
    session = root / f"{prefix}_{strategy}" / "sessions" / f"trade_date={date}"
    session.mkdir(parents=True)
    pd.DataFrame([{"strategy_id": strategy, "run_state": run_state, "status": "READY", "reason": ""}]).to_csv(
        session / "strategy_status.csv", index=False
    )
    (session / "manifest.json").write_text(json.dumps({
        "schema_version": "paper_session/1.2", "status": "COMPLETE", "book_kind": "FORWARD", "trade_date": date,
        "created_at": f"{date}T19:30:00+08:00", "previous_session": None,
    }), encoding="utf-8")
    pd.DataFrame([{"strategy_id": strategy, "stock_code": "000001", "score": 1.0}]).to_parquet(
        session / "signals.parquet", index=False
    )
    pd.DataFrame([{"strategy_id": strategy, "stock_code": "000001", "planned_entry_date": date}]).to_parquet(
        session / "planned_orders.parquet", index=False
    )
    fill = {
        "execution_status": "REJECTED" if lot else "FILLED",
        "reject_reason": "LOT_TOO_SMALL" if lot else "",
        "run_state": run_state,
        "requested_notional": 100.0,
        "filled_notional": 0.0 if lot else 100.0,
        "requested_shares": 10.0,
        "filled_shares": 0.0 if lot else 10.0,
        "model_entry_price": 10.0,
    }
    pd.DataFrame([fill]).to_parquet(session / "fills.parquet", index=False)
    pd.DataFrame([{
        "strategy_id": strategy, "stock_code": "000001", "trade_date": date,
        "weight": 0.01, "run_state": run_state,
    }]).to_parquet(session / "holdings.parquet", index=False)
    pd.DataFrame([{"trade_date": date, "net_return": 0.01}]).to_parquet(session / "daily_pnl.parquet", index=False)
    pd.DataFrame([{
        "strategy_id": strategy, "trade_date": date, "net_return": 0.01,
        "capital_usage": 0.01, "nav": 1.01,
    }]).to_parquet(session.parent.parent / "paper_daily_pnl.parquet", index=False)
    (session / "paper_report.html").write_text("<html>report</html>", encoding="utf-8")


def test_build_index_writes_daily_and_latest_pages(tmp_path: Path, monkeypatch) -> None:
    output = tmp_path / "paper"
    profile = tmp_path / "profile.yaml"
    profile.write_text("unused", encoding="utf-8")
    monkeypatch.setattr(
        candidate_index,
        "load_config",
        lambda _, **_kwargs: SimpleNamespace(allocations=(SimpleNamespace(strategy_id="alpha", enabled=True), SimpleNamespace(strategy_id="beta", enabled=True))),
    )
    _make_book(output, "book", "alpha", "2026-07-24", "ACTIVE")
    _make_book(output, "book", "beta", "2026-07-24", "SHADOW", lot=True)

    payload = candidate_index.build_index(output, "book", "2026-07-24", profile)
    daily = tmp_path / "candidate-index" / "trade_date=2026-07-24"
    assert payload["summary"]["strategy_count"] == 2
    assert payload["summary"]["active_lot_too_small"] == 0
    assert payload["summary"]["signals"] == 2
    assert payload["summary"]["paper_order_signals"] == 2
    assert payload["summary"]["research_signals"] == 0
    assert payload["summary"]["planned_orders"] == 2
    assert payload["summary"]["evidence_class_counts"] == {"same_day_forward": 2}
    assert payload["schema_version"] == "candidate_index/2.1"
    assert payload["summary"]["strategies_with_signals"] == 2
    assert payload["summary"]["error_count"] == 0
    assert payload["summary"]["artifact_committed"] == 2
    assert payload["summary"]["current_signal_ready"] == 2
    assert payload["evidence_funnel"]["runnable"] == 2
    assert payload["family_summary"]
    assert (daily / "index.html").exists()
    assert (daily / "index.json").exists()
    text = (daily / "index.html").read_text(encoding="utf-8")
    assert "alpha" in text and "beta" in text
    assert "重复选股组" in text
    assert "候选证据漏斗" in text
    assert "全策略比较图" in text and "策略筛选与排名" in text
    assert "chart-metric" in text and "data-sort" in text
    assert "预算成交率（模型价）" in text
    assert "总组合资金使用率" in text
    assert "数据口径警告" in text
    assert "paper_report.html" in text
    alpha = next(row for row in payload["rows"] if row["strategy_id"] == "alpha")
    assert (daily / alpha["report_link"]).resolve() == (
        output / "book_alpha" / "sessions" / "trade_date=2026-07-24" / "paper_report.html"
    ).resolve()
    assert (tmp_path / "candidate-index" / "latest.html").exists()

    candidate_index.build_index(output, "book", "2026-07-23", profile)
    latest = (tmp_path / "candidate-index" / "latest.html").read_text(encoding="utf-8")
    assert "trade_date=2026-07-24" in latest


def test_fill_ratios_separate_execution_coverage_from_slippage_cash_overshoot() -> None:
    fills = pd.DataFrame([{
        "requested_notional": 10_000.0,
        "filled_notional": 10_005.0,
        "requested_shares": 1_000.0,
        "filled_shares": 1_000.0,
        "model_entry_price": 10.0,
        "paper_fill_price": 10.005,
    }])
    ratios = candidate_index._fill_ratios(fills)
    assert ratios["fill_ratio"] == pytest.approx(1.0)
    assert ratios["share_fill_ratio"] == pytest.approx(1.0)
    assert ratios["notional_fill_ratio"] == pytest.approx(1.0005)


def test_effective_units_correct_legacy_manifest_without_discarding_record() -> None:
    effective, recorded, corrected = candidate_index._effective_unit_contract(
        "fina_indicator", "financial indicator ratios as decimal"
    )
    assert "netprofit_yoy=percentage_points" in effective
    assert recorded == "financial indicator ratios as decimal"
    assert corrected is True


def test_total_capital_usage_applies_only_configured_portfolio_allocation(tmp_path: Path) -> None:
    output = tmp_path / "paper"
    _make_book(output, "book", "alpha", "2026-07-24", "ACTIVE")
    session = output / "book_alpha" / "sessions" / "trade_date=2026-07-24"
    pd.DataFrame([{"trade_date": "2026-07-24", "net_return": 0.0, "capital_usage": 0.5}]).to_parquet(
        session / "daily_pnl.parquet", index=False
    )
    manifest = json.loads((session / "manifest.json").read_text(encoding="utf-8"))
    manifest["execution_contract"] = {"total_capital_base_cny": 10_000_000.0}
    (session / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    active = candidate_index._book_row(output / "book_alpha", "alpha", "2026-07-24", tmp_path, 0.2)
    shadow = candidate_index._book_row(output / "book_alpha", "alpha", "2026-07-24", tmp_path, 0.0)

    assert active["capital_usage_sleeve"] == 0.5
    assert active["capital_usage_total"] == 0.1
    assert active["sleeve_capital_base_cny"] == 2_000_000.0
    assert shadow["capital_usage_total"] == 0.0


def test_first_negative_observation_has_nonzero_drawdown(tmp_path: Path) -> None:
    book = tmp_path / "book"
    book.mkdir()
    pd.DataFrame([{
        "strategy_id": "alpha", "trade_date": "2026-07-24", "net_return": -0.01,
    }]).to_parquet(book / "paper_daily_pnl.parquet", index=False)
    performance = candidate_index._book_performance(book, "alpha", "2026-07-24")
    assert performance["cumulative_return"] == pytest.approx(-0.01)
    assert performance["max_drawdown"] == pytest.approx(-0.01)


def test_build_index_regenerates_missing_report_and_surfaces_corrupt_fills(tmp_path: Path, monkeypatch) -> None:
    output = tmp_path / "custom-output"
    profile = tmp_path / "profile.yaml"
    profile.write_text("unused", encoding="utf-8")
    monkeypatch.setattr(
        candidate_index,
        "load_config",
        lambda _, **_kwargs: SimpleNamespace(allocations=(SimpleNamespace(strategy_id="alpha", enabled=True),)),
    )
    _make_book(output, "book", "alpha", "2026-07-24", "ACTIVE")
    session = output / "book_alpha" / "sessions" / "trade_date=2026-07-24"
    (session / "paper_report.html").unlink()
    monkeypatch.setattr(
        candidate_index,
        "generate_paper_session_report",
        lambda session_dir, run_id: (session_dir / "paper_report.html").write_text("report", encoding="utf-8"),
    )

    payload = candidate_index.build_index(output, "book", "2026-07-24", profile)
    assert payload["summary"]["reports"] == 1
    assert payload["summary"]["error_count"] == 0
    report_link = payload["rows"][0]["report_link"]
    daily = tmp_path / "candidate-index" / "trade_date=2026-07-24"
    assert (daily / report_link).resolve() == (session / "paper_report.html").resolve()

    (session / "fills.parquet").write_text("not parquet", encoding="utf-8")
    payload = candidate_index.build_index(output, "book", "2026-07-24", profile)
    assert payload["summary"]["error_count"] == 1
    assert payload["rows"][0]["errors"][0].startswith("invalid_fills:")


def test_build_index_refreshes_existing_reports(tmp_path: Path, monkeypatch) -> None:
    output = tmp_path / "paper"
    profile = tmp_path / "profile.yaml"
    profile.write_text("unused", encoding="utf-8")
    monkeypatch.setattr(
        candidate_index,
        "load_config",
        lambda _, **_kwargs: SimpleNamespace(allocations=(SimpleNamespace(strategy_id="alpha", enabled=True),)),
    )
    _make_book(output, "book", "alpha", "2026-07-24", "ACTIVE")
    generated: list[Path] = []

    def regenerate(session_dir: Path, run_id: str) -> Path:
        generated.append(session_dir)
        path = session_dir / "paper_report.html"
        path.write_text("refreshed", encoding="utf-8")
        return path

    monkeypatch.setattr(candidate_index, "generate_paper_session_report", regenerate)
    candidate_index.build_index(output, "book", "2026-07-24", profile, refresh_reports=True)
    assert len(generated) == 1
    assert (generated[0] / "paper_report.html").read_text(encoding="utf-8") == "refreshed"


def test_index_does_not_overwrite_unknown_session_schema(tmp_path: Path, monkeypatch) -> None:
    output = tmp_path / "paper"
    profile = tmp_path / "profile.yaml"
    profile.write_text("unused", encoding="utf-8")
    monkeypatch.setattr(candidate_index, "load_config", lambda _, **_kwargs: SimpleNamespace(allocations=(SimpleNamespace(strategy_id="alpha", enabled=True),)))
    _make_book(output, "book", "alpha", "2026-07-24", "ACTIVE")
    session = output / "book_alpha" / "sessions" / "trade_date=2026-07-24"
    (session / "paper_report.html").unlink()
    manifest = json.loads((session / "manifest.json").read_text(encoding="utf-8"))
    manifest["schema_version"] = "paper_session/99.0"
    (session / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    called = []
    monkeypatch.setattr(candidate_index, "generate_paper_session_report", lambda *_: called.append(True))
    payload = candidate_index.build_index(output, "book", "2026-07-24", profile, refresh_reports=True)
    assert not called
    assert "unsupported_report_schema" in payload["rows"][0]["errors"]


def test_index_keeps_inventory_only_rows_without_fake_session(tmp_path: Path, monkeypatch) -> None:
    output = tmp_path / "paper"
    profile = tmp_path / "profile.yaml"
    profile.write_text("unused", encoding="utf-8")
    monkeypatch.setattr(candidate_index, "load_config", lambda _, **_kwargs: SimpleNamespace(allocations=(
        SimpleNamespace(strategy_id="alpha", enabled=True, run_state="ACTIVE"),
        SimpleNamespace(strategy_id="blocked", enabled=True, run_state="ERROR_BLOCKED"),
    )))
    _make_book(output, "book", "alpha", "2026-07-24", "ACTIVE")
    payload = candidate_index.build_index(output, "book", "2026-07-24", profile)
    blocked = next(row for row in payload["rows"] if row["strategy_id"] == "blocked")
    assert blocked["status"] == "INVENTORY_ONLY"
    assert blocked["session_status"] == "NOT_APPLICABLE"
    assert blocked["errors"] == []


def test_index_flags_an_unexpected_inventory_only_session(tmp_path: Path, monkeypatch) -> None:
    output = tmp_path / "paper"
    profile = tmp_path / "profile.yaml"
    profile.write_text("unused", encoding="utf-8")
    monkeypatch.setattr(candidate_index, "load_config", lambda _, **_kwargs: SimpleNamespace(allocations=(
        SimpleNamespace(strategy_id="blocked", enabled=True, run_state="ERROR_BLOCKED"),
    )))
    _make_book(output, "book", "blocked", "2026-07-24", "ERROR_BLOCKED")
    payload = candidate_index.build_index(output, "book", "2026-07-24", profile)
    assert "inventory_only_session_exists" in payload["rows"][0]["errors"]
