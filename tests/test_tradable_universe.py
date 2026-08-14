from __future__ import annotations

import pandas as pd
import pytest

from short_alpha_admission_extensions.strategies.tradable_universe import TradableUniversePolicy, apply_tradable_universe


class _Provider:
    def __init__(self) -> None:
        self.codes = ["sh.600000", "sh.688001", "bj.830001", "sz.000001", "sz.000002", "sz.000003"]
        self.date = pd.Timestamp("2026-07-28")

    def universe(self, pool, as_of=None):
        assert pool == "csi1000"
        return self.codes

    def read(self, dataset_id, request):
        if dataset_id == "stk_limit":
            return pd.DataFrame({
                "stock_code": self.codes, "trade_date": [self.date] * len(self.codes),
                "up_limit": [11.0] * len(self.codes), "down_limit": [9.0] * len(self.codes),
            })
        if dataset_id == "st_flags_pit":
            return pd.DataFrame({
                "stock_code": self.codes, "trade_date": [self.date] * len(self.codes),
                "is_st_pit": [False, False, False, True, False, False],
            })
        return pd.DataFrame()


def test_signal_pool_excludes_board_st_suspension_and_limit_locked_names() -> None:
    provider = _Provider()
    panel = pd.DataFrame({
        "stock_code": provider.codes,
        "trade_date": [provider.date] * len(provider.codes),
        "close": [10.0, 10.0, 10.0, 10.0, 10.0, 11.0],
        "volume_shares": [1.0] * 5 + [1.0],
        "amount_cny": [1_000.0, 1_000.0, 1_000.0, 1_000.0, 0.0, 1_000.0],
    })
    eligible, audit = apply_tradable_universe(
        panel, provider, "2026-07-28", "2026-07-28",
        policy=TradableUniversePolicy(min_amount_20d_cny=0.0, min_history_days=1),
    )
    assert eligible["stock_code"].tolist() == ["sh.600000"]
    reasons = dict(zip(audit["stock_code"], audit["eligibility_reason"]))
    assert reasons["sh.688001"] == "board_excluded"
    assert reasons["bj.830001"] == "board_excluded"
    assert reasons["sz.000001"] == "st_signal_date"
    assert reasons["sz.000002"] == "suspended_signal_date"
    assert reasons["sz.000003"] == "limit_locked_signal_date"


def test_signal_pool_fails_closed_without_required_limit_data() -> None:
    class MissingLimitProvider(_Provider):
        def read(self, dataset_id, request):
            if dataset_id == "stk_limit":
                return pd.DataFrame()
            return super().read(dataset_id, request)

    panel = pd.DataFrame({
        "stock_code": ["sh.600000"], "trade_date": [pd.Timestamp("2026-07-28")],
        "close": [10.0], "volume_shares": [1.0], "amount_cny": [1_000.0],
    })
    with pytest.raises(RuntimeError, match="stk_limit"):
        apply_tradable_universe(panel, MissingLimitProvider(), "2026-07-28", "2026-07-28")
