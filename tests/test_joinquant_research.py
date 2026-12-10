from pathlib import Path

import pandas as pd
from pandas.testing import assert_series_equal

from scripts.prepare_joinquant_ah_quotes import normalize_quotes
from short_alpha_admission.plugins.configs import run_config
from short_alpha_admission.plugins.registry import resolve_registry
from short_alpha_admission_extensions.strategies.joinquant_research import (
    AH_ID,
    AH_PROFILE,
    BREADTH_ID,
    PROFILE,
    TURNOVER_ID,
    _breadth_recovery,
    _turnover_conditioned_momentum,
)

ROOT = Path(__file__).resolve().parents[1]


def test_joinquant_candidates_stay_in_research_presets() -> None:
    daily = run_config(PROFILE, project_root=ROOT)
    ah = run_config(AH_PROFILE, project_root=ROOT)
    unified = run_config("unified_portfolio_v1", project_root=ROOT)
    new = {BREADTH_ID, TURNOVER_ID, AH_ID}
    assert not new.intersection(row.strategy_id for row in unified.allocations)
    assert {row.strategy_id for row in daily.allocations} >= {BREADTH_ID, TURNOVER_ID}
    assert {row.strategy_id for row in ah.allocations} == {AH_ID}
    assert all(row.allocation == 0 and row.observe_when_zero for row in (*daily.allocations, *ah.allocations))
    assert len(resolve_registry(ROOT, sorted(new))) == 3


def test_net_high_recovery_cannot_trigger_before_the_crossing() -> None:
    dates = pd.bdate_range("2026-01-05", periods=25)
    breadth = pd.DataFrame({
        "trade_date": dates.repeat(10),
        "industry_l2": "Materials",
        "extreme": [-1] * 10 + [0] * 240,
    })
    result = _breadth_recovery(breadth, dates).set_index("trade_date").confirmed
    assert not result.iloc[0]
    assert result.iloc[1:21].all()
    assert not result.iloc[21:].any()


def test_conditional_momentum_flips_high_turnover_and_ignores_future_row() -> None:
    dates = pd.bdate_range("2026-01-05", periods=22)
    panel = pd.DataFrame({
        "trade_date": dates.repeat(2),
        "stock_code": ["a", "b"] * len(dates),
        "turnover_rate_f_pct": [x for day in range(len(dates)) for x in (3 * day, day)],
        "daily_ret": 0.01,
    })
    keys = ["stock_code", "trade_date"]
    factor = _turnover_conditioned_momentum(panel, panel[keys], dates)
    day = dates[-2]
    assert factor.loc[(day, "a")] < 0 < factor.loc[(day, "b")]
    changed = panel.assign(daily_ret=panel.daily_ret.where(panel.trade_date.lt(dates[-1]), 0.80))
    modified = _turnover_conditioned_momentum(changed, changed[keys], dates)
    assert_series_equal(factor.loc[:day], modified.loc[:day])


def test_ah_snapshot_uses_currency_normalized_ratio_without_percent_conversion() -> None:
    raw = pd.DataFrame({
        "ts_code": ["601068.SH"],
        "hk_code": ["02068.HK"],
        "trade_date": ["20250812"],
        "close": [5.14],
        "hk_close": [2.60],
        "ah_comparison": [2.16],
    })
    pair = normalize_quotes(raw, "20250812").iloc[0]
    assert pair.stock_code == "sh.601068"
    assert pair.ah_ratio == 2.16
    assert pair.trade_date == pd.Timestamp("2025-08-12")
