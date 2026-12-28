import pandas as pd
import pytest

from short_alpha_admission.execution.simulator import round_entry_shares
from short_alpha_admission.execution.sizing import round_single_entry_shares
from short_alpha_admission.paper.rebalance import plan_netted_delta_orders
from short_alpha_admission.review.overlap import _drawdown
from short_alpha_admission_extensions.builder_handover import _known_at


@pytest.mark.parametrize(
    "code,cash,qty",
    [
        ("sh.600001", 979.99, 0),
        ("sh.600001", 980, 100),
        ("sh.600001", 1960, 200),
        ("sh.688001", 1960, 200),
        ("bj.920001", 1960, 200),
        ("sh.688001", 1959.99, 0),
    ],
)
def test_replay_and_paper_agree(code, cash, qty):
    assert round_single_entry_shares(cash / 9.8, code) == qty
    assert (
        round_entry_shares(pd.Series([cash / 9.8]), pd.Series([code]), 100).iloc[0]
        == qty
    )
    plan = plan_netted_delta_orders(
        pd.DataFrame([{"stock_code": code, "target_weight": 1.0}]),
        None,
        capital_base_cny=cash,
        reference_prices={code: 9.8},
    )
    assert plan.iloc[0].order_shares == qty


def test_first_loss_and_after_close_cutoff():
    assert _drawdown(pd.Series([-0.1, 0.0, 0.01])).min() == pytest.approx(-0.1)
    dates = pd.Series(pd.to_datetime(["2026-01-05"]))
    assert _known_at(object(), ["stock_daily"], dates).iloc[0].hour == 16
    feeds = ["stock_daily", "daily_basic"]
    with pytest.raises(ValueError, match="evidence"):
        _known_at(object(), feeds, dates)

    class Provider:
        def known_at(self, datasets, dates):
            return dates.dt.tz_localize("Asia/Shanghai") + pd.Timedelta(hours=self.hour)

    provider = Provider()
    provider.hour = 16
    assert _known_at(provider, feeds, dates).iloc[0].hour == 20
    provider.hour = 21
    assert _known_at(provider, feeds, dates).iloc[0].hour == 21
