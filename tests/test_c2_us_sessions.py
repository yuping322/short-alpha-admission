"""Replay lagging US data without sharing a stale date between instruments."""
import json

import pandas as pd
import pytest

from scripts import c2_us_sessions as feeds


DAY = "2026-12-30"


def _chart(tick="2026-12-29 21:00:00Z"):
    return json.dumps({"chart": {"result": [{
        "meta": {"symbol": "SPY", "currency": "USD", "regularMarketPrice": 102,
                 "regularMarketTime": int(pd.Timestamp(tick).timestamp())},
        "timestamp": [int(pd.Timestamp("2026-12-28 14:30Z").timestamp())],
        "indicators": {"quote": [{"close": [101]}]},
    }]}}).encode()


def test_lagging_spy_uses_only_the_completed_session(monkeypatch):
    sessions = feeds.expected_closes(DAY)
    assert sessions.index.strftime("%Y-%m-%d").tolist() == ["2026-12-28", "2026-12-29"]
    assert feeds.expected_closes("2026-12-29").index[0] == pd.Timestamp("2026-12-24")
    monkeypatch.setattr(feeds, "_read", lambda url: _chart())

    def history(symbol, *args, **kwargs):
        dates = sessions.index if symbol == "^VIX" else sessions.index[:-1]
        return pd.DataFrame({"trade_date": dates, "close": 10.0})

    frames, sources = feeds.fetch_us_closes(DAY, "2026-08-12", history)
    assert sources == {"SPY": "yahoo_chart", "^VIX": "yahoo_history"}
    assert frames["SPY"].close.tolist() == [101.0, 102.0]
    assert frames["SPY"].trade_date.equals(frames["^VIX"].trade_date)


@pytest.mark.parametrize("tick", ["2026-12-29 20:59:59Z", "2026-12-30 21:00:00Z"])
def test_partial_or_future_quote_cannot_patch_a_missing_close(monkeypatch, tick):
    monkeypatch.setattr(feeds, "_read", lambda url: _chart(tick))
    with pytest.raises(RuntimeError, match="missing SPY closes"):
        feeds.fetch_us_closes(DAY, "2026-08-12", lambda *a, **kw: pd.DataFrame())


def test_vix_fallback_and_rejection_of_stale_or_invalid_values(monkeypatch):
    sessions = feeds.expected_closes(DAY)

    def history(symbol, *args, **kwargs):
        if symbol == "^VIX":
            raise RuntimeError("source temporarily unavailable")
        return pd.DataFrame({"trade_date": sessions.index, "close": [101, 102]})

    def fetch(url):
        assert "cdn.cboe.com/" in url
        return b"DATE,CLOSE\n12/28/2026,17.00\n12/29/2026,16.00\n12/30/2026,99.00\n"

    monkeypatch.setattr(feeds, "_read", fetch)
    frames, sources = feeds.fetch_us_closes(DAY, "2026-08-12", history)
    assert sources["^VIX"] == "cboe_history"
    assert frames["^VIX"].close.tolist() == [17.0, 16.0]
    for bad in [b"12/24/2026,16.00", b"12/29/2026,nan", b"12/29/2026,0"]:
        monkeypatch.setattr(feeds, "_read", lambda url: b"DATE,CLOSE\n12/28/2026,17.00\n" + bad)
        with pytest.raises(RuntimeError, match="missing .VIX closes"):
            feeds.fetch_us_closes(DAY, "2026-08-12", history)
