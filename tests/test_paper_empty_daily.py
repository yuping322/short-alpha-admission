from __future__ import annotations

from types import SimpleNamespace

import pandas as pd

from short_alpha_admission.paper.main import _annotate_daily_run_state


def test_empty_daily_frame_accepts_run_state_annotation() -> None:
    daily = pd.DataFrame()

    result = _annotate_daily_run_state(
        daily,
        [SimpleNamespace(strategy_id="empty_strategy")],
        {"empty_strategy": "SHADOW"},
        {"empty_strategy": 0.0},
    )

    assert result.empty
    assert result.columns.empty
