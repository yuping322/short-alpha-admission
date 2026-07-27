from pathlib import Path
from types import SimpleNamespace

import pandas as pd

from ops import candidate_index


def _make_book(root: Path, prefix: str, strategy: str, date: str, run_state: str, *, lot: bool = False) -> None:
    session = root / f"{prefix}_{strategy}" / "sessions" / f"trade_date={date}"
    session.mkdir(parents=True)
    pd.DataFrame([{"strategy_id": strategy, "run_state": run_state, "status": "READY", "reason": ""}]).to_csv(
        session / "strategy_status.csv", index=False
    )
    pd.DataFrame([{"status": "COMPLETE"}]).to_json(session / "manifest.json")
    fill = {
        "execution_status": "REJECTED" if lot else "FILLED",
        "reject_reason": "LOT_TOO_SMALL" if lot else "",
        "run_state": run_state,
        "requested_notional": 100.0,
        "filled_notional": 0.0 if lot else 100.0,
    }
    pd.DataFrame([fill]).to_parquet(session / "fills.parquet", index=False)
    pd.DataFrame([{"trade_date": date, "net_return": 0.01}]).to_parquet(session / "daily_pnl.parquet", index=False)
    (session / "paper_report.html").write_text("<html>report</html>", encoding="utf-8")


def test_build_index_writes_daily_and_latest_pages(tmp_path: Path, monkeypatch) -> None:
    output = tmp_path / "paper"
    profile = tmp_path / "profile.yaml"
    profile.write_text("unused", encoding="utf-8")
    monkeypatch.setattr(
        candidate_index,
        "load_config",
        lambda _: SimpleNamespace(allocations=(SimpleNamespace(strategy_id="alpha", enabled=True), SimpleNamespace(strategy_id="beta", enabled=True))),
    )
    _make_book(output, "book", "alpha", "2026-07-24", "ACTIVE")
    _make_book(output, "book", "beta", "2026-07-24", "SHADOW", lot=True)

    payload = candidate_index.build_index(output, "book", "2026-07-24", profile)
    daily = tmp_path / "candidate-index" / "trade_date=2026-07-24"
    assert payload["summary"]["strategy_count"] == 2
    assert payload["summary"]["active_lot_too_small"] == 0
    assert (daily / "index.html").exists()
    assert (daily / "index.json").exists()
    text = (daily / "index.html").read_text(encoding="utf-8")
    assert "alpha" in text and "beta" in text
    assert "paper_report.html" in text
    assert (tmp_path / "candidate-index" / "latest.html").exists()
