"""End-to-end causal tests on synthetic inputs, no network or live book."""
from dataclasses import replace
from datetime import date
import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest

from scripts.run_c2_premarket_gapguard import evaluate_c2_premarket
from short_alpha_admission.contracts.signals import validate_signals
from short_alpha_admission_extensions.research.paper_review.c2_shadow import (
    Minute, Receipt, ShadowPolicy, replay_c2_shadow,
)
from short_alpha_admission_extensions.strategies.idx_rebal_semiannual import (
    audit_index_market, build_idx_rebal_semiannual,
)


ANN = dict(ann_date="2026-05-29", index_code="000852", stock_code="600000.SH",
           adv20_cny=50_000_000, pre20_ret=0.02, is_st=False, action="ADD",
           effective_date="2026-06-15", published_at="2026-05-29T12:00:00Z")


def _signals(*events):
    return build_idx_rebal_semiannual(
        Path.cwd(), "2026-05-29", "2026-05-29", data_provider=None,
        events_df=pd.DataFrame(events),
    )[0]


def test_announcement_and_exchange_keys():
    signals = _signals(ANN, dict(ANN, stock_code="SZ.000001"), dict(ANN, stock_code="600001.SH", action="DELETE"))
    assert set(signals.stock_code) == {"sh.600000", "sz.000001"}
    validate_signals(signals)
    assert signals.known_at.dt.hour.eq(20).all()
    with pytest.raises(ValueError, match="duplicate"):
        _signals(ANN, dict(ANN, stock_code="sh.600000"))
    with pytest.raises(ValueError, match="exchange"):
        _signals(dict(ANN, stock_code="600000.SZ"))
    assert _signals(dict(ANN, published_at="2026-05-29T20:00:01+08:00")).empty
    assert _signals(dict(ANN, trade_date="2026-05-29", ann_date="2026-06-01")).empty
    assert _signals(dict(ANN, effective_date="2026-05-29")).empty
    assert _signals(dict(ANN, published_at=None)).empty
    pd.testing.assert_frame_equal(
        _signals(ANN), _signals(ANN, dict(ANN, ann_date="2026-06-02", stock_code="invalid"))
    )


def test_market_unmatched_suspended_missing_and_duplicates():
    signals = _signals(*(dict(ANN, stock_code=f"60000{i}.SH") for i in range(5)))
    base = dict(trade_date="2026-05-29", stock_code="sh.600000", close=12,
                industry="bank", volume_shares=100_000)
    market = pd.DataFrame([
        base, dict(base, stock_code="600001.SH", industry=""),
        dict(base, stock_code="600002.SH", close=None),
        dict(base, stock_code="600003.SH", volume_shares=0),
    ])
    match = audit_index_market(signals, market)
    assert match.market_status.tolist() == ["matched", "missing_industry", "missing_price", "suspended", "missing_row"]
    with pytest.raises(pd.errors.MergeError):
        audit_index_market(signals, pd.concat([market, market]))
    assert audit_index_market(signals, pd.DataFrame()).market_status.eq("missing_row").all()


POLICY = ShadowPolicy("live_ortho_hybrid_v0141", "trial-a", "a"*40, 1_000_000, 0.2, 3, 5, 2, 15)
CN = [date(2026, 12, day) for day in (21, 22, 23)]
US = [date(2026, 12, day) for day in (18, 21)]


def _decision(*, spy=95, vix=100, gap=1.0, last=100, n=60, day=CN[1], dates=US):
    return evaluate_c2_premarket(
        trade_date=day.isoformat(), spy_series=pd.Series([100., spy], index=dates),
        vix_series=pd.Series([100., vix], index=dates), etf_159915_open=gap,
        etf_159915_prev_close=1.0, bond_511260_close=pd.Series(
            [100.]*(n-1)+[last], index=pd.bdate_range(end=day, periods=n+1)[:-1]),
    )


def _receipt(decision=None, **data):
    doc = dict(decision or _decision(), checked_at="2026-12-22T09:26:30+08:00",
               completed_at="2026-12-22T09:27:00+08:00", review_only=False)
    doc.update(data)
    raw = json.dumps(doc).encode()
    return Receipt(raw, hashlib.sha256(raw).hexdigest(), "witness#1", POLICY.revision,
                   "schedule", "2026-12-22T01:28:00Z")


def _bar(t="09:30", etf="159915.SZ", day=22, volume=50_000):
    return Minute(f"2026-12-{day}T{t}:00+08:00", etf, 1.6, volume, True, True)


def _run(receipts, bars, policy=POLICY):
    return replay_c2_shadow(policy, receipts, bars, cn_sessions=CN, us_sessions=US)


@pytest.mark.parametrize("spy,vix,gap,last,action,etf", [
    (95, 100, 1, 100, "BUY_159915", "159915.SZ"),
    (98, 100, 1.01, 99, "BUY_159915", "159915.SZ"),
    (100, 115, 1.01, 100, "BUY_159915", "159915.SZ"),
    (95, 100, 1.02, 100, "SKIP_GAP_GUARD", "511260.SH"),
    (100, 100, 1, 100, "PARK_511260", "511260.SH"),
    (100, 100, 1, 99, "PARK_511360", "511360.SH"),
])
def test_verified_decision_buys_only_in_subsequent_tradable_minutes(spy, vix, gap, last, action, etf):
    decision = _decision(spy=spy, vix=vix, gap=gap, last=last)
    assert (decision["action"], decision["target_etf"]) == (action, etf)
    receipt = _receipt(decision)
    quotes = [_bar("09:25", etf), _bar("09:30", etf, volume=0), _bar("09:31", etf), _bar("09:30", etf, 23)]
    evidence, rows = _run([receipt], quotes)
    assert evidence.status.tolist() == ["selected"]
    assert rows.status.tolist() == ["buy", "sell"]
    assert rows.minute_start.iloc[0].strftime("%H:%M") == "09:31"
    assert rows.quantity.tolist() == [2500, 2500]
    assert rows.shares.tolist() == [2500, 0]
    assert rows.cash_cny.iloc[-1] == pytest.approx(200_000 - 10 - 1.6)
    assert rows.origin_sha256.iloc[-1] == receipt.sha256


@pytest.mark.parametrize("bad", [
    replace(_receipt(), raw=b"{}"), replace(_receipt(), revision="b"*40),
    replace(_receipt(), visible_at="2026-12-22T09:30:00+08:00"),
    replace(_receipt(), visible_at="2026-12-22T09:26:59+08:00"),
    replace(_receipt(), visible_at="2026-12-22T09:29:00"),
    replace(_receipt(), event="workflow_dispatch"), _receipt(review_only=True),
    _receipt(trade_date="2026-12-21"), _receipt(target_etf="511260.SH"),
    _receipt(etf_159915_open=1.02), _receipt(panic_triggered=False),
    _receipt(sleeve_allocation=1), _receipt(us_signal_date="2026-12-18"),
    _receipt(bond_signal_date="2026-12-18"), _receipt(bond_observations=59),
])
def test_unverified_attempts_do_not_deploy_cash(bad):
    evidence, rows = _run([bad], [_bar()])
    assert evidence.status.ne("selected").all()
    assert rows.status.eq("no_verified_decision").all() and rows.cash_cny.eq(200_000).all()


def test_retries_replacements_and_two_books_are_idempotent():
    original = _receipt()
    later = replace(_receipt(_decision(spy=100)), visible_at="2026-12-22T09:29:00+08:00")
    candidates = [later, original, original]
    for policy in [POLICY, replace(POLICY, profile="live_ortho_hybrid_v0143", instance_id="trial-b")]:
        receipts, ledger = _run(candidates, [_bar()], policy)
        assert receipts.status.tolist() == ["superseded_attempt", "selected", "duplicate"]
        assert ledger.status.tolist() == ["buy", "exit_blocked"]
        assert ledger.instance_id.eq(policy.instance_id).all()
        assert ledger.cash_cny.nunique() == 1 and ledger.shares.eq(2500).all()
        pd.testing.assert_frame_equal(ledger, _run(candidates[::-1], [_bar()], policy)[1])


def test_no_quotes_no_fill_and_no_intraday_backdating():
    assert _run([_receipt()], [])[1].status.iloc[0] == "no_executable_minute_or_lot"
    assert _run([_receipt()], [_bar()], replace(POLICY, etf_name_cap=.05))[1].status.iloc[0] == "name_cap_conflict"
    delayed = replace(_receipt(), visible_at="2026-12-22T09:29:55+08:00")
    bars = [_bar(), _bar("09:31"), _bar("09:30", day=23, volume=2_000)]
    _, rows = _run([delayed], bars)
    assert rows.minute_start.iloc[0].minute == 31
    assert rows.status.tolist() == ["buy", "sell", "exit_blocked"]
    assert rows.shares.iloc[-1] == 2400


def test_ma60_prior_us_market_labels_holiday_and_dst():
    assert _decision(n=59)["action"] == "DATA_UNAVAILABLE"
    # Friday after Thanksgiving, then Monday after US DST change.
    for day, dates in [
        (date(2026, 11, 27), ["2026-11-24T21:00:00Z", "2026-11-25T21:00:00Z"]),
        (date(2026, 3, 10), ["2026-03-06T21:00:00Z", "2026-03-09T20:00:00Z"]),
    ]:
        result = _decision(day=day, dates=pd.to_datetime(dates))
        assert result["us_signal_date"] == dates[1][:10]
        assert result["action"] == "BUY_159915"


def test_switching_etfs_cannot_reuse_sell_minute_or_blocked_cash():
    parked = _receipt(_decision(spy=100))
    next_day = _receipt(
        trade_date="2026-12-23", us_signal_date="2026-12-22", us_base_date="2026-12-21",
        bond_signal_date="2026-12-22", checked_at="2026-12-23T09:26:00+08:00",
        completed_at="2026-12-23T09:27:00+08:00",
    )
    receipts = [parked, replace(next_day, visible_at="2026-12-23T09:28:00+08:00")]
    quotes = [_bar(etf="511260.SH"), _bar(day=23), _bar("09:32", day=23)]
    calendar = dict(cn_sessions=CN, us_sessions=[*US, CN[1]])
    _, blocked = replay_c2_shadow(POLICY, receipts, quotes, **calendar)
    assert blocked.status.tolist() == ["buy", "exit_blocked"]
    quotes.append(_bar(etf="511260.SH", day=23))
    _, bought = replay_c2_shadow(POLICY, receipts, quotes, **calendar)
    assert bought.status.tolist() == ["buy", "sell", "buy"]
    assert bought.minute_start.iloc[-1].minute == 32
