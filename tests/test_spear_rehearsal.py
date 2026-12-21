from dataclasses import replace
import json
from pathlib import Path

import pandas as pd
import pytest

from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission.paper import main, spear
from short_alpha_admission.plugins.configs import run_config


ROOT = Path(__file__).resolve().parents[1]


def _options(tmp_path):
    config = run_config(spear.PROFILE, project_root=ROOT)
    return dict(
        root=tmp_path, project_root=ROOT, strategy_ids=list(spear.CAPS),
        config=config, config_id=spear.PROFILE, run_id=spear.PROFILE,
        history_start="2026-11-01", output_root=tmp_path,
        capital_base_cny=1_000_000, account_execution=True,
    )


@pytest.mark.parametrize("changes", [
    {"run_id": "other"}, {"book_kind": "FORWARD"}, {"config_id": "other"},
    {"account_execution": False},
])
def test_spear_limits_are_isolated(tmp_path, changes):
    with pytest.raises(ValueError, match="exceeds card max"):
        main.run_paper_daily(trade_date="2026-12-07", **{**_options(tmp_path), **changes})


def test_spear_sizing_and_next_day_fills_use_signal_day_budgets(tmp_path, monkeypatch):
    opts = _options(tmp_path)
    specs = main.resolve_registry(ROOT, opts["strategy_ids"])
    codes = [f"sh.{600000 + i}" for i in range(27)]

    def synthetic(spec):
        def build(_root, _start, end, *, data_provider):
            selected = []
            if spec.strategy_id == spear.BASE:
                selected = codes[:25]
            elif spec.strategy_id == "linear_trend_momentum_v1" and end == "2026-12-08":
                selected = codes[25:]
            raw = pd.DataFrame({"stock_code": selected, "signal_date": end})
            return normalise_signals(raw, spec.strategy_id, spec.version, spec.hold_days,
                                     "test", "test", "test", "next_vwap"), pd.DataFrame()
        return replace(spec, builder=build)

    class Provider:
        def read(self, dataset, request):
            dates = pd.bdate_range(request.start, request.end)
            if dataset == "trade_calendar":
                return pd.DataFrame({"trade_date": dates, "is_open": 1})
            frame = pd.MultiIndex.from_product(
                [dates, codes], names=["trade_date", "stock_code"]
            ).to_frame(index=False)
            if dataset == "stock_daily":
                return frame.assign(open=10., close=10., vwap=10., volume_shares=1_000_000, amount_cny=50_000_000)
            if dataset == "stk_limit":
                return frame.assign(up_limit=12., down_limit=8.)
            if dataset == "st_flags_pit":
                return frame.assign(is_st_pit=False)
            if dataset == "industry_pit":
                return frame.assign(industry_l2=frame.stock_code.str[-1])
            raise AssertionError(dataset)

        def snapshot(self):
            return {}

    monkeypatch.setattr(main, "resolve_registry", lambda *_: [synthetic(s) for s in specs])
    monkeypatch.setattr(main, "local_provider_from_config", lambda *_: Provider())
    monkeypatch.setattr(main, "_source_health", lambda *_: pd.DataFrame())
    first = main.run_paper_daily(trade_date="2026-12-07", **opts)
    planned = pd.read_parquet(first / "planned_orders.parquet")
    assert planned.strategy_allocation.eq(1.0).all()
    assert planned.capital_base_cny.eq(1_000_000).all()
    assert planned.feasible_portfolio_weight.sum() == pytest.approx(1.0)
    second = main.run_paper_daily(trade_date="2026-12-08", **opts)
    manifest = json.loads((second / "manifest.json").read_text())
    assert manifest["signal_sizing_budgets"][spear.BASE] == pytest.approx(0.70)
    assert manifest["rehearsal_sleeve_caps"] == spear.CAPS
    assert pd.read_parquet(second / "holdings.parquet").shares.sum() > 95_000
    assert main.run_paper_daily(trade_date="2026-12-08", **opts) == second
    assert main.load_card(specs[0].card_path).max_portfolio_weight == 0.20


def test_spear_rejects_invalid_frozen_budget():
    pending = pd.DataFrame({"strategy_id": [spear.BASE, spear.BASE], "strategy_allocation": [1., .6]})
    with pytest.raises(ValueError, match="Invalid frozen"):
        spear.settlement_budgets(pending)
    with pytest.raises(ValueError, match="Invalid frozen"):
        spear.settlement_budgets(pending.assign(strategy_id="linear_trend_momentum_v1", strategy_allocation=.41))
