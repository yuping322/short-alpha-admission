from __future__ import annotations

import pandas as pd

from short_alpha_admission.paper import _source_health


class _Card:
    strategy_id = "micro_cap_core_v2"
    data_sources = [{"logical_name": "fina_indicator"}]


class _Provider:
    def __init__(self):
        self.codes = [f"sh.{i:06d}" for i in range(20)]

    def universe(self, pool, as_of=None):
        assert pool == "csi1000"
        return self.codes

    def read(self, dataset_id, request):
        assert dataset_id == "fina_indicator"
        return pd.DataFrame({
            "stock_code": self.codes,
            "pub_date": pd.to_datetime(["2026-06-30"] * len(self.codes)),
            "stat_date": pd.to_datetime(["2026-03-31"] * len(self.codes)),
            "roe_waa": [0.1] * len(self.codes),
        })


def test_quarterly_financial_source_is_checked_as_of_trade_date():
    health = _source_health(_Provider(), [_Card()], "2026-07-17")
    row = health.iloc[0]
    assert row["status"] == "PASS"
    assert str(row["reason"]).startswith("pit_asof_coverage:")
