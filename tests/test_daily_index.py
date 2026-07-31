import json
from pathlib import Path

from ops import daily_index


def test_daily_index_keeps_formal_and_candidate_links_separate(tmp_path: Path) -> None:
    formal = tmp_path / "formal-index" / "trade_date=2026-07-30"
    candidate = tmp_path / "candidate-index" / "trade_date=2026-07-30"
    formal.mkdir(parents=True)
    candidate.mkdir(parents=True)
    (formal / "index.html").write_text("formal", encoding="utf-8")
    (candidate / "index.html").write_text("candidate", encoding="utf-8")
    (formal / "index.json").write_text(json.dumps({
        "summary": {"portfolio": {"latest_nav": 1.01, "cumulative_return": 0.01, "max_drawdown": -0.02}, "signals": 3, "fills": 2},
    }), encoding="utf-8")
    (candidate / "index.json").write_text(json.dumps({
        "summary": {"strategy_count": 10, "return_observation_strategies": 4, "error_count": 0},
        "candidate_portfolio": {"cumulative_return": 0.02},
    }), encoding="utf-8")
    out = daily_index.build_index(
        tmp_path / "daily-index", "2026-07-30",
        formal_index=tmp_path / "formal-index", candidate_index=tmp_path / "candidate-index",
    )
    text = out.read_text(encoding="utf-8")
    assert "正式盘" in text and "候选盘" in text
    assert "formal-index" in text and "candidate-index" in text
    assert "不共享 NAV" in text
    assert (out.parent.parent / "latest.html").exists()
