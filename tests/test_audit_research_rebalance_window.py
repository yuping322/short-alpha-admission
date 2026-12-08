import pandas as pd
import pytest

from scripts.audit_research_rebalance_window import audit_order


def test_minute_capacity_and_vwap_use_realized_amount_and_volume():
    clock = list(pd.date_range("2026-11-23 09:45", "2026-11-23 11:30", freq="15min"))
    clock += list(pd.date_range("2026-11-23 13:15", "2026-11-23 15:00", freq="15min"))
    bars = pd.DataFrame({
        "bar_end": clock, "open": 10.0, "close": 10.0, "high": 10.2, "low": 9.9,
        "volume_lots": 20_000, "amount_cny": 20_020_000,
    })
    official = pd.Series({"open": 10.0, "close": 10.0, "vol": 320_000, "amount": 320_320})
    buy = audit_order(600_000, 1, official, bars, "next_open")
    assert buy["audit_status"] == "validated"
    assert buy["fillable_notional"] == pytest.approx(400_000)
    assert buy["vwap_slippage_bp"] == pytest.approx(10)
    sell = audit_order(300_000, -1, official, bars, "next_close")
    assert sell["vwap_slippage_bp"] == pytest.approx(-10)
    assert sell["adverse_bar_slippage_bp"] == pytest.approx(100)
    assert audit_order(300_000, -1, official, bars.iloc[:-1], "next_close") == {
        "audit_status": "incomplete_bars",
    }
