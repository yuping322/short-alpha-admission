from __future__ import annotations

import pandas as pd
import pytest

from short_alpha_admission.etf.defense import Market, _premium, backtest


def test_premium_uses_only_previously_announced_nav_and_expires_it() -> None:
    days = pd.bdate_range("2026-04-06", periods=10)
    code = "513100.SH"
    close = pd.DataFrame({code: [105.0] * len(days)}, index=days)
    nav = pd.DataFrame({
        "ts_code": [code, code],
        "nav_date": [days[0], days[0]],
        "ann_date": [days[1], days[3]],
        "unit_nav": [100.0, 110.0],
        "update_flag": ["0", "1"],
    })
    guard = _premium(nav, close, close * 0 + 1)[code]
    assert pd.isna(guard.iloc[1])
    assert guard.iloc[2] == pytest.approx(.05)
    assert guard.iloc[3] == pytest.approx(.05)
    assert guard.iloc[4] == pytest.approx(105 / 110 - 1)
    assert pd.isna(guard.iloc[6])


def test_next_open_strategy_bears_old_overnight_move_and_costs_on_both_legs() -> None:
    days = pd.bdate_range("2026-04-06", periods=3)
    opens = pd.DataFrame({"518880.SH": [100, 100, 81], "511010.SH": [100, 100, 100]}, index=days)
    close = opens.copy()
    close.loc[days[1], "518880.SH"] = 90
    market = Market(opens, close, opens * 0 + 100_000_000, opens, opens)
    targets = pd.DataFrame([
        (days[0], days[1], "518880.SH", 1.0),
        (days[1], days[2], "511010.SH", 1.0),
    ], columns=["signal_date", "effective_date", "security_code", "target_weight"])
    pnl = backtest(market, targets, days[0], days[-1], 10)
    assert pnl["nav"].iloc[0] == 1
    assert pnl["nav"].iloc[1] == pytest.approx(.90 / 1.001)
    assert pnl["nav"].iloc[2] == pytest.approx(.81 / 1.001 * .999 / 1.001)
    assert pnl["gross_turnover"].iloc[2] == pytest.approx(1 + .999 / 1.001)
