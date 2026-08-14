from __future__ import annotations

import pandas as pd

from short_alpha_admission.review.disposition import strategy_disposition_board


def test_disposition_board_identifies_pause_reduce_retain_and_thin_alpha() -> None:
    single = pd.DataFrame({
        "strategy_id": ["lhb", "e5c", "moneyflow", "industry"],
        "strategy_version": ["v1"] * 4,
        "ann_return": [-0.5, -0.08, 0.08, 0.01],
        "sharpe": [-3.0, -0.7, 0.8, 0.2],
        "max_drawdown": [-0.9, -0.4, -0.2, -0.1],
        "avg_active_positions": [10, 50, 20, 1.5],
    })
    combo = pd.DataFrame({
        "comparison": ["leave_one_out"] * 4,
        "removed_strategy_id": ["lhb", "e5c", "moneyflow", "industry"],
        "delta_sharpe_vs_base": [0.5, 0.08, -0.4, -0.07],
        "delta_total_return_vs_base": [0.1, 0.1, -0.1, -0.01],
    })
    board = strategy_disposition_board(single, combo).set_index("strategy_id")
    assert board.loc["lhb", "research_disposition"] == "PAUSE_CANDIDATE"
    assert board.loc["e5c", "research_disposition"] == "REDUCE_CANDIDATE"
    assert board.loc["moneyflow", "research_disposition"] == "RETAIN_PAPER"
    assert board.loc["industry", "research_disposition"] == "WATCH_THIN_ALPHA"
    assert board["application_status"].eq("HUMAN_REVIEW_ONLY_NOT_APPLIED").all()
