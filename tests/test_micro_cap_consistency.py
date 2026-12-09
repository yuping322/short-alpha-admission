import numpy as np
import pandas as pd
import pytest

from scripts.research_micro_cap_consistency import replay
from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission_extensions.research.micro_cap_consistency import consistency_gate, gate_executions


def test_consistency_gate_keeps_bear_state_until_recovery_or_bull_reset():
    dates = pd.bdate_range("2024-01-01", periods=245)
    codes = [f"sz.{i:06d}" for i in range(200)]
    universe = pd.MultiIndex.from_product([dates, codes], names=["trade_date", "stock_code"]).to_frame(index=False)
    universe["market_cap_cny"] = np.tile(np.arange(1, 201), len(dates)) * 1e8
    universe["eligible"] = True
    quiet = [-.01] * 4 + [.01] * 4 + [0., 0.] + [0.] * 190
    universe["daily_return"] = np.tile(quiet, len(dates))
    smallest = universe["stock_code"].isin(codes[:9])
    universe.loc[smallest & universe["trade_date"].isin(dates[[240, 243]]), "daily_return"] = -.03
    universe.loc[smallest & universe["trade_date"].eq(dates[242]), "daily_return"] = .03
    benchmark = pd.Series(np.linspace(3000, 2700, len(dates)), index=dates)
    benchmark.iloc[-1] = 3300

    gate = consistency_gate(universe, benchmark)
    assert gate.loc[dates[240:245], "clear"].tolist() == [True, True, False, True, False]
    assert not gate.loc[dates[238], "available"]
    assert gate.loc[dates[240], "consistency"] == pytest.approx(.9)
    assert gate.loc[dates[-1], "reason"] == "BULL_RESET"
    pd.testing.assert_frame_equal(gate.iloc[:-1], consistency_gate(
        universe.loc[universe["trade_date"].lt(dates[-1])], benchmark.iloc[:-1],
    ))


def test_gate_exits_next_session_and_keeps_original_entry_sizing():
    dates = pd.bdate_range("2026-07-01", periods=6)
    gate = pd.Series([False, False, True, True, False, False], index=dates)
    baseline = pd.DataFrame({
        "signal_date": dates[[0, 1, 2, 4]],
        "entry_date": dates[[1, 2, 3, 5]],
        "can_enter": [True] * 4,
        "filled_weight": [.2] * 4,
        "hold_days": [5] * 4,
    })
    result = gate_executions(baseline, gate, dates)
    assert result.index.tolist() == [0, 1, 3]
    assert result["hold_days"].tolist() == [3, 2, 5]
    assert result["filled_weight"].tolist() == [.2] * 3
    assert baseline["hold_days"].tolist() == [5] * 4
    with pytest.raises(ValueError, match="every replay session"):
        gate_executions(baseline, gate.iloc[:-1], dates)


def test_replay_charges_early_exit_and_does_not_earn_returns_after_exit():
    dates = pd.bdate_range("2026-06-01", periods=10)
    closes = pd.Series([10., 10., 10., 10., 10., 10., 9.8, 9.4, 9.2, 9.2])
    prices = pd.DataFrame({
        "trade_date": dates, "stock_code": "sz.000001", "open": closes, "vwap": closes, "close": closes,
        "pre_close": closes.shift().fillna(10.), "volume": 10_000_000., "amount_cny": 100_000_000.,
        "up_limit": 11., "down_limit": 8., "is_st_static": False,
    })
    signals = normalise_signals(pd.DataFrame({"signal_date": dates[[4, 6]], "stock_code": "sz.000001"}),
                                "baseline", "v1", 5, "window", "fixture", "fixture", entry_model="next_vwap")
    gate = pd.DataFrame({"clear": [False] * 5 + [True] * 5, "available": True}, index=dates)
    results = replay(signals, prices, gate, dates, .0015)
    baseline, overlay = results["baseline"], results["consistency"]
    assert overlay.loc[dates[5], "net_return"] == pytest.approx(baseline.loc[dates[5], "net_return"])
    assert overlay.loc[dates[6], "net_return"] < baseline.loc[dates[6], "net_return"]
    assert overlay.loc[dates[7]:, "net_return"].eq(0.).all()
    assert baseline.loc[dates[7], "net_return"] < 0.
