from __future__ import annotations

import pandas as pd

from short_alpha_admission_extensions.policies.regime import regime_history


class _BatchProvider:
    def __init__(self):
        self.calls: list[str] = []
        self.dates = pd.date_range("2025-01-01", periods=25, freq="D")

    def universe(self, pool: str, as_of: str | None = None):
        assert pool == "csi1000"
        return ["sz.000001", "sz.000002"]

    def read(self, dataset_id, request):
        self.calls.append(dataset_id)
        if dataset_id == "benchmark_csi1000":
            return pd.DataFrame({"trade_date": self.dates, "close": range(100, 125)})
        if dataset_id == "stock_daily":
            rows = []
            for code, offset in [("sz.000001", 0), ("sz.000002", 1)]:
                for i, date in enumerate(self.dates):
                    rows.append({"stock_code": code, "trade_date": date, "close": 100 + i + offset, "amount_cny": 1_000_000})
            return pd.DataFrame(rows)
        if dataset_id == "stk_limit":
            return pd.DataFrame({
                "stock_code": [code for code in ["sz.000001", "sz.000002"] for _ in self.dates],
                "trade_date": list(self.dates) * 2,
                "up_limit": 120.0,
                "down_limit": 80.0,
            })
        raise AssertionError(dataset_id)


def test_regime_history_batches_stock_inputs_once():
    provider = _BatchProvider()
    result = regime_history(provider, "2025-01-01", "2025-01-25")
    assert len(result) == 25
    assert result["status"].notna().all()
    assert result["market_phase"].notna().all()
    assert result["market_phase_label"].notna().all()
    assert provider.calls.count("stock_daily") == 1
    assert provider.calls.count("stk_limit") == 1
