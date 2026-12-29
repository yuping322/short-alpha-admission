"""Full registry builders, with independent clocks for the index components."""

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission_extensions.research.paper_review.calendar_replay import (
    DIVIDEND, L3A, TREND, replay_calendar,
)
from short_alpha_admission_extensions.strategies.review_calendar import ReviewCalendar


ROOT = Path(__file__).resolve().parents[1]


class Feed:
    def __init__(self):
        self.days = pd.bdate_range("2024-01-01", periods=215).delete([134, 145, 150, 151])
        self.anchor = self.days[130]
        self.codes = [f"sh.{600000+i}" for i in range(120)]
        d, i = np.indices((len(self.days), len(self.codes))).reshape(2, -1)
        symbols = np.take(self.codes, i)
        self.prices = pd.DataFrame({
            "stock_code": symbols, "trade_date": self.days[d], "close": 10 + i / 100,
            "amount_cny": 1e8, "volume_shares": 1e7, "pct_change": 0.,
        })
        # Cycle the best 20 names across disjoint cohorts; slot 0 must not
        # inherit the original roster from slots 1 and 2.
        q = (i + 20 * ((d - 130) // 10)) % 120
        self.basics = self.prices[["stock_code", "trade_date"]].assign(
            dv_ttm=q / 12, turnover_rate_f_pct=4 - q / 60, pb=2.,
            pe_ttm=30 - q / 6, circ_mv_cny=1e9 + i * 1e7,
        )
        self.industries = self.prices[["stock_code", "trade_date"]].assign(
            industry_l2=np.take([f"sector{k}" for k in range(12)], i % 12)
        )
        self.pools = {}
        for j, pool in enumerate(("csi300", "csi500", "csi1000")):
            self.pools[pool] = pd.MultiIndex.from_product(
                [self.days[j::15], self.codes[j::3]], names=["snapshot_date", "stock_code"]
            ).to_frame(index=False)

    def universe_history(self, pool, start, end):
        src = self.pools[pool]
        return src.loc[src.snapshot_date <= end].copy()

    def read(self, dataset, request):
        if dataset == "st_flags_pit":
            return self.prices[["trade_date", "stock_code"]].assign(is_st_pit=False)
        if dataset == "stock_basic":
            return pd.DataFrame({"stock_code": self.codes, "is_st_static": False})
        frame = {"stock_daily": self.prices, "daily_basic": self.basics, "industry_pit": self.industries}[dataset]
        if request.stock_codes:
            frame = frame.loc[frame.stock_code.isin(request.stock_codes)]
        return frame.loc[frame.trade_date.between(request.start, request.end)].copy()


def run(feed, sid, through, **kw):
    return replay_calendar(ROOT, sid, feed, ReviewCalendar(feed.days, feed.anchor), through, **kw)


@pytest.mark.parametrize("sid,step,single", [(L3A, 10, False), (L3A, 30, True),
                                             (DIVIDEND, 30, False), (TREND, 20, False)])
def test_rebuild_and_resume_across_holidays(sid, step, single):
    feed = Feed()
    cut, end = feed.days[158], feed.days[200]
    full, log, final = run(feed, sid, end, single_tranche=single)
    assert list(full.signal_date.unique()) == list(feed.days[130:201:step])
    assert log.loc[log.due, "entry_fraction"].max() <= 1 / final["n_tranches"] + 1e-9
    assert (log.loc[~log.due, "status"] == "not_due").all()
    # Pretend the local cache is five sessions shorter, with full warmup.
    feed.prices = feed.prices.loc[feed.prices.trade_date >= feed.days[5]]
    feed.basics = feed.basics.loc[feed.basics.trade_date >= feed.days[5]]
    prefix, log1, checkpoint = run(feed, sid, cut, single_tranche=single)
    suffix, log2, resumed = run(feed, sid, end, single_tranche=single,
                                previous=json.loads(json.dumps(checkpoint)))
    combined = pd.concat([prefix, suffix], ignore_index=True)
    cols = ["signal_date", "stock_code", "score_raw", "target_weight", "tranche_divisor"]
    pd.testing.assert_frame_equal(full[cols].reset_index(drop=True), combined[cols])
    pd.testing.assert_frame_equal(log, pd.concat([log1, log2], ignore_index=True))
    assert resumed == final


def test_only_rotating_tranche_is_emitted_and_empty_days_do_not_move_phase():
    feed = Feed()
    feed.prices.loc[feed.prices.trade_date == feed.days[150], "volume_shares"] = 0
    signals, log, ckpt = run(feed, L3A, feed.days[160])
    assert log.loc[log.due, "slot"].tolist() == [0, 1, 2, 0]
    assert log.loc[20, "status"] == "no_selection"
    assert not ckpt["buffer"][2]
    assert signals.groupby("signal_date").size().tolist() == [20, 20, 20]
    assert set(signals.loc[signals.signal_date == feed.days[130], "stock_code"]) != set(ckpt["buffer"][1])
    assert not any(code in set(feed.pools["csi300"].stock_code) for code in signals.stock_code)
    ckpt["buffer"][0] = []
    with pytest.raises(ValueError, match="before checkpoint"):
        run(feed, L3A, feed.days[180], previous=ckpt)


def test_replay_blocks_revised_history_missing_data_and_stale_snapshots():
    feed = Feed()
    _, _, prev = run(feed, L3A, feed.days[155])
    feed.basics.loc[feed.basics.trade_date == feed.anchor, "dv_ttm"] = 0.
    with pytest.raises(ValueError, match="before checkpoint"):
        run(feed, L3A, feed.days[160], previous=prev)
    feed.prices = feed.prices.loc[feed.prices.trade_date != feed.days[16]]
    with pytest.raises(ValueError, match="warmup session"):
        run(feed, L3A, feed.days[160])
    feed.pools["csi300"] = feed.pools["csi300"].head(40)
    with pytest.raises(ValueError, match="stale"):
        run(feed, DIVIDEND, feed.days[160])
    feed.pools["csi500"] = feed.pools["csi500"].iloc[:0]
    with pytest.raises(ValueError, match="csi500"):
        run(feed, L3A, feed.days[160])
