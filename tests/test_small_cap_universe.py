from __future__ import annotations

import pandas as pd

from short_alpha_admission_extensions.strategies.small_cap_universe import apply_universe_history


def test_apply_universe_history_does_not_backfill_future_snapshot() -> None:
    panel = pd.DataFrame({
        "trade_date": pd.to_datetime(["2024-12-31", "2025-01-02", "2025-01-03", "2025-01-03"]),
        "stock_code": ["sh.600000", "sh.600000", "sh.600000", "sz.000001"],
        "value": [1, 2, 3, 4],
    })
    history = pd.DataFrame({
        "snapshot_date": pd.to_datetime(["2025-01-02", "2025-01-02", "2025-01-03"]),
        "stock_code": ["sh.600000", "sz.000001", "sz.000001"],
        "weight": [0.5, 0.5, 1.0],
    })

    result = apply_universe_history(panel, history)

    assert result["trade_date"].min() == pd.Timestamp("2025-01-02")
    assert not (
        result["trade_date"].eq(pd.Timestamp("2025-01-03"))
        & result["stock_code"].eq("sh.600000")
    ).any()
    assert (
        result["trade_date"].eq(pd.Timestamp("2025-01-03"))
        & result["stock_code"].eq("sz.000001")
    ).any()
