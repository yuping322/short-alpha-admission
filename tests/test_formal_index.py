import json
from pathlib import Path

import pandas as pd
import pytest

from ops import formal_index


def _make_formal_book(tmp_path: Path) -> tuple[Path, Path]:
    output = tmp_path / "paper"
    book = output / "formal_book"
    session = book / "sessions" / "trade_date=2026-07-30"
    session.mkdir(parents=True)
    pd.DataFrame([{
        "strategy_id": "alpha", "run_state": "ACTIVE", "status": "READY",
        "reason": "", "history_signal_count": 2, "current_signal_count": 1,
    }]).to_csv(session / "strategy_status.csv", index=False)
    pd.DataFrame([{"strategy_id": "alpha", "stock_code": "000001"}]).to_parquet(session / "signals.parquet", index=False)
    pd.DataFrame([{"strategy_id": "alpha", "stock_code": "000001"}]).to_parquet(session / "planned_orders.parquet", index=False)
    pd.DataFrame([{
        "strategy_id": "alpha", "execution_status": "FILLED", "reject_reason": "",
        "requested_notional": 100.0, "filled_notional": 95.0,
    }]).to_parquet(session / "fills.parquet", index=False)
    pd.DataFrame([{
        "strategy_id": "alpha", "stock_code": "000001", "weight": 0.05,
        "filled_notional": 95.0, "exit_status": "OPEN", "day_index": 1,
    }]).to_parquet(session / "holdings.parquet", index=False)
    pd.DataFrame([{
        "strategy_id": "alpha", "trade_date": "2026-07-30", "net_return": 0.01,
        "portfolio_contribution": 0.002, "capital_usage": 0.05, "active_positions": 1,
    }]).to_parquet(session / "daily_pnl.parquet", index=False)
    pd.DataFrame([{
        "strategy_id": "alpha", "dataset_id": "stock_daily", "status": "PASS",
        "reason": "ok", "row_count": 1,
    }]).to_parquet(session / "data_health.parquet", index=False)
    pd.DataFrame([{
        "strategy_id": "alpha", "weight_multiplier": 1.0, "enabled": True,
        "recommended_action": "KEEP", "gate_mode": "FORMAL",
    }]).to_csv(session / "activation_candidate_plan.csv", index=False)
    pd.DataFrame([{"trade_date": "2026-07-30", "net_return": 0.002}]).to_parquet(
        book / "paper_portfolio_daily_pnl.parquet", index=False
    )
    (book / "paper_report.html").write_text("<html>book</html>", encoding="utf-8")
    (session / "paper_report.html").write_text("<html>session</html>", encoding="utf-8")
    (session / "regime_snapshot.json").write_text(json.dumps({
        "status": "RISK_ON", "market_phase": "DIFFUSION", "health_status": "PASS",
        "median_ret_5d": 0.01, "median_ret_20d": 0.02,
        "limit_up_rate": 0.03, "limit_down_rate": 0.01,
    }), encoding="utf-8")
    (session / "manifest.json").write_text(json.dumps({
        "status": "COMPLETE", "data_release_id": "release",
        "computation_contract_hash": "contract",
        "data_health": {"warn_count": 0, "block_count": 0},
    }), encoding="utf-8")
    return output, tmp_path / "formal-index"


def test_formal_index_builds_daily_dashboard(tmp_path: Path) -> None:
    output, index_root = _make_formal_book(tmp_path)
    payload = formal_index.build_index(output, "formal_book", "2026-07-30", index_root=index_root)
    daily = index_root / "trade_date=2026-07-30"
    assert payload["schema_version"] == "formal_index/1.0"
    assert payload["summary"]["signals"] == 1
    assert payload["summary"]["holding_count"] == 1
    assert (daily / "index.html").exists()
    assert (daily / "index.json").exists()
    text = (daily / "index.html").read_text(encoding="utf-8")
    assert "组合趋势" in text
    assert "策略组合贡献" in text
    assert "市场状态与激活计划" in text
    assert "模型到 Paper 的收益偏差" in text
    assert "<svg" in text
    assert (index_root / "latest.html").exists()


def test_formal_index_rejects_corrupt_session_artifact(tmp_path: Path) -> None:
    output, index_root = _make_formal_book(tmp_path)
    session = output / "formal_book" / "sessions" / "trade_date=2026-07-30"
    (session / "fills.parquet").write_text("not parquet", encoding="utf-8")

    with pytest.raises(Exception):
        formal_index.build_index(output, "formal_book", "2026-07-30", index_root=index_root)


def test_formal_index_rejects_non_object_manifest(tmp_path: Path) -> None:
    output, index_root = _make_formal_book(tmp_path)
    session = output / "formal_book" / "sessions" / "trade_date=2026-07-30"
    (session / "manifest.json").write_text("[]", encoding="utf-8")

    with pytest.raises(ValueError, match="expected a JSON object"):
        formal_index.build_index(output, "formal_book", "2026-07-30", index_root=index_root)
