"""As-of PCR, adjusted breadth and isolated 510050 sensitivity checks."""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission_extensions.research.paper_review.panic_pcr import compare
from short_alpha_admission_extensions.strategies.sniper_panic_pcr_breadth import (
    build_sniper_panic_pcr_breadth,
)


class _Feed:
    def __init__(self):
        self.days = pd.bdate_range("2026-01-02", periods=82)
        self.start = str(self.days[74].date())
        self.end = str(self.days[-1].date())
        # On day 75, four stocks have fallen and one is rising after a
        # two-for-one split. The sixth stock is below the raw price floor.
        rows = []
        for j in range(6):
            idx = np.arange(len(self.days))
            price = 16 + 0.02 * idx
            if j != 4:
                price = price * np.where(idx < 75, 1, 0.92 - 0.01 * j)
            raw = price / np.where(idx < 75, 1, 8 if j == 5 else 2)
            for i, day in enumerate(self.days):
                rows.append(dict(
                    trade_date=day, stock_code=f"sh.60000{j}", close=raw[i],
                    amount_cny=1e8, down_limit=raw[i] * (1 if j == 3 else 0.91),
                    pct_change=100 * (price[i] / price[i - 1] - 1) if i else 0,
                    pe_ttm=10 + j,
                ))
        prices = pd.DataFrame(rows)
        self.raw = pd.DataFrame({
            "trade_date": self.days, "option_symbol": "510050",
            "pcr_volume": np.arange(len(self.days)) % 10 + 80.0,
        })
        self.raw.loc[75:, "pcr_volume"] = 70.0
        pcr = self.raw[["trade_date", "pcr_volume"]].copy()
        pcr.loc[75, "pcr_volume"] = 150.0
        self.tables = {
            "stock_daily": prices.drop(columns="pe_ttm"),
            "daily_basic": prices[["trade_date", "stock_code", "pe_ttm"]],
            "fina_indicator": pd.DataFrame({
                "stock_code": prices.stock_code.unique(),
                "pub_date": self.days[0], "roe": 8.0,
            }),
            "benchmark_csi1000": pd.DataFrame({
                "trade_date": self.days, "close": np.where(np.arange(len(self.days)) < 75, 100, 93),
            }),
            "st_flags_pit": prices[["trade_date", "stock_code"]].assign(is_st_pit=False),
            "option_pcr": pcr,
        }

    def read(self, key, request):
        frame = self.tables.get(key, pd.DataFrame()).copy()
        if "trade_date" in frame:
            frame = frame.loc[frame.trade_date.between(request.start, request.end)]
        return frame

    def known_at(self, sources, dates):
        # A provider can return a RangeIndex, even for non-contiguous rows.
        hour = 20 if "option_pcr" in sources else 17
        return dates.dt.tz_localize("Asia/Shanghai").reset_index(drop=True) + pd.Timedelta(hours=hour)

    def build(self, end=None):
        return build_sniper_panic_pcr_breadth(
            Path.cwd(), self.start, end or self.end, data_provider=self,
        )


def test_split_breadth_with_raw_floor_and_locked_down():
    feed = _Feed()
    raw = pd.concat([feed.raw, feed.raw.assign(option_symbol="510300", pcr_volume=777.0)])
    sessions, signals = compare(feed, raw, feed.start, feed.end)
    event = sessions.loc[sessions.trade_date.eq(feed.days[75])].iloc[0]
    assert event.raw_symbol_count == 2
    assert event.pcr_volume_510050 == 70
    assert event.breadth_count == 5
    assert event.breadth20 == pytest.approx(0.2)
    assert not event.breadth_only
    assert event.trigger_provider and not event.trigger_510050
    assert event.pcr_source_provider == "option_pcr_underlying_unverified"
    assert event.pcr_source_510050 == "option_symbol_510050"
    assert signals.membership.eq("provider_only").all()
    assert set(signals.stock_code) == {"sh.600000", "sh.600001", "sh.600002"}
    assert feed.tables["option_pcr"].loc[75, "pcr_volume"] == 150


def test_same_close_cannot_change_reference_and_future_gap_cannot_retag_signals():
    feed = _Feed()
    feed.tables["option_pcr"].loc[32, "pcr_volume"] = np.nan
    short_signals, short = feed.build(str(feed.days[75].date()))
    assert short.iloc[-1].pcr_history_n == 59
    prior = feed.tables["option_pcr"].loc[15:74, "pcr_volume"]
    assert short.iloc[-1].pcr_q90_lag60 == pytest.approx(prior.quantile(0.90))
    assert short.iloc[-1].pcr_z60_lag == pytest.approx((150 - prior.mean()) / prior.std())
    feed.tables["option_pcr"].loc[76:, "pcr_volume"] = np.nan
    # Remove the sole rising name on later sessions, opening the breadth branch.
    st = feed.tables["st_flags_pit"]
    st.loc[st.trade_date.gt(feed.days[75]) & st.stock_code.eq("sh.600004"), "is_st_pit"] = True
    signals, daily = feed.build()
    pd.testing.assert_frame_equal(short, daily.iloc[:len(short)])
    pd.testing.assert_frame_equal(short_signals, signals.iloc[:len(short_signals)])
    assert daily.iloc[-1].pcr_reason == "stale"
    assert daily.iloc[2].pcr_reason == "missing"
    assert signals.known_at.notna().all()
    fallback = signals.defect_tags.str.contains("pcr_fallback_breadth_only")
    assert fallback.any() and not fallback.all()
    assert signals.loc[fallback, "known_at"].dt.hour.eq(17).all()
    assert signals.loc[~fallback, "known_at"].dt.hour.eq(20).all()


def test_partial_st_table_cannot_infer_past_from_future():
    feed = _Feed()
    st = feed.tables["st_flags_pit"]
    feed.tables["st_flags_pit"] = st.loc[
        st.trade_date.gt(feed.days[75]) | st.stock_code.eq("sh.600000")
    ].copy()
    partial = feed.tables["st_flags_pit"]
    partial.loc[partial.stock_code.eq("sh.600000"), "is_st_pit"] = True
    _, short = feed.build(str(feed.days[75].date()))
    _, full = feed.build()
    assert short.iloc[-1].breadth_count == full.iloc[1].breadth_count == 0
    assert not short.iloc[-1].trigger


@pytest.mark.parametrize("problem", ["aggregate", "other", "duplicate", "missing"])
def test_510050_never_relabels_another_series(problem):
    feed = _Feed()
    raw = feed.raw.copy()
    if problem == "aggregate":
        raw = raw.drop(columns="option_symbol")
    elif problem == "other":
        raw["option_symbol"] = "510300"
    elif problem == "missing":
        raw["pcr_volume"] = np.nan
    else:
        raw = pd.concat([raw, raw.iloc[:1]])
    with pytest.raises(ValueError, match="510050|option_symbol"):
        compare(feed, raw, feed.start, feed.end)
