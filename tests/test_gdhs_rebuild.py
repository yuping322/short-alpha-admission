from __future__ import annotations

import numpy as np
import pandas as pd

from short_alpha_admission_extensions.data_sources.gdhs_refresh import _forward_fill_daily


def test_forward_fill_normalizes_mixed_parquet_timestamp_units() -> None:
    events = pd.DataFrame({
        "stock_code": ["sh.600000"],
        "source_ann_date": pd.Series(["2026-07-23"], dtype="datetime64[ns]"),
        "source_end_date": pd.to_datetime(["2026-06-30"]),
        "gdhs_count_current": [1000.0],
        "holder_number_1q": [1100.0],
        "gdhs_change_pct": [-0.09],
    })
    trade_dates = pd.DataFrame({
        "trade_date": pd.Series(["2026-07-23", "2026-07-24"], dtype="datetime64[us]"),
    })

    result = _forward_fill_daily(events, trade_dates)

    assert result["trade_date"].dtype == np.dtype("datetime64[ns]")
    assert result["trade_date"].tolist() == list(pd.to_datetime(["2026-07-23", "2026-07-24"]))
