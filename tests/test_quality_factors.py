from __future__ import annotations

import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission_extensions.strategies.quality_factors import merge_quality_into_panel


class _Provider:
    def read(self, _dataset_id: str, _request: DataRequest) -> pd.DataFrame:
        return pd.DataFrame({
            "stock_code": ["sh.600000", "sh.600000"],
            "pub_date": pd.to_datetime(["2026-04-25", "2026-04-25"]),
            "stat_date": pd.to_datetime(["2025-12-31", "2026-03-31"]),
            "roe_waa": [8.0, 2.5],
            "netprofit_yoy": [10.0, 20.0],
            "ocf_to_profit": [90.0, 110.0],
        })


def test_same_day_financial_reports_use_latest_fiscal_period() -> None:
    panel = pd.DataFrame({
        "stock_code": ["sh.600000"],
        "trade_date": pd.to_datetime(["2026-04-26"]),
    })

    merged = merge_quality_into_panel(
        panel, _Provider(), DataRequest.build("2026-01-01", "2026-04-26"),
        required_columns=("roe_waa", "netprofit_yoy", "ocf_to_profit"),
    )

    assert merged.loc[0, "roe_waa"] == 2.5
    assert merged.loc[0, "netprofit_yoy"] == 20.0
