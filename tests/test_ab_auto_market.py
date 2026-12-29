"""No external service, real-format calendars, daily units and suspension flags."""

from datetime import date
import hashlib
import json

import pandas as pd
import pytest

from short_alpha_admission_extensions.research.ab_review.auto_market import (
    TushareClient,
    prepare_market,
)
from short_alpha_admission_extensions.research.paper_review.__main__ import table

START = date(2026, 12, 18)
END = date(2026, 12, 21)
CODES = ["sz.002221", "sh.600000"]


class Quotes:
    def __init__(self, error=""):
        self.error = error
        self.days = ["20261103", "20261218", "20261221"]

    def query(self, endpoint, *, fields, **kw):
        day = kw.get("trade_date")
        data = []
        if endpoint == "trade_cal":
            dates = pd.date_range(kw["start_date"], kw["end_date"]).strftime("%Y%m%d")
            assert dates[0] == self.days[0] and dates[-1] == self.days[-1]
            data = [[d, str(int(d in self.days))] for d in reversed(dates)]
        elif endpoint == "index_daily":
            data = [[kw["ts_code"], d, 1.5] for d in self.days]
        elif endpoint == "daily":
            data = [["600000.SH", day, 10, 11, 9, 10, 10, 100, 100, 0]]
            if day != self.days[-1]:
                data.append(["002221.SZ", day, 10, 11, 9, 10, 10, 100, 100, 0])
        elif endpoint == "stock_st":
            data = [["002221.SZ" if day == self.days[1] else "600099.SH", day]]
        elif endpoint == "stk_limit":
            data = [[code, day, 10, 11, 9] for code in ("600000.SH", "002221.SZ")]
        elif endpoint == "suspend_d":
            data = [["002221.SZ", day, None, "S"]]
        else:
            raise AssertionError(endpoint)
        out = pd.DataFrame(data, columns=fields.split(","))
        if endpoint == self.error:
            return out.iloc[1:]
        if self.error == "partial" and endpoint == "suspend_d":
            out["suspend_timing"] = "09:30-10:00"
        if self.error == "amount" and endpoint == "daily":
            out["amount"] *= 1000
        if self.error == "future" and endpoint == "stock_st":
            out["trade_date"] = "20261222"
        return out


def test_offline_market_conversions_pit_and_suspension(tmp_path):
    out = tmp_path / "market"
    prepare_market(CODES, START, END, out, api=Quotes())
    bars = table(out / "bars.parquet")
    assert len(bars) == 6
    first, signal, closed = list(bars[bars.stock_code.eq("sz.002221")].itertuples())
    assert first.volume == 10_000 and first.amount_cny == 100_000 and first.vwap == 10
    assert not first.is_st_pit and signal.is_st_pit and not closed.is_st_pit
    assert closed.tradestatus == closed.volume == 0 and pd.isna(closed.vwap)
    assert closed.close == 10 and closed.up_limit == 11
    assert len(table(out / "calendar.csv")) == 49
    assert table(out / "benchmark.csv").benchmark_return.eq(0.015).all()
    meta = json.loads((out / "market.json").read_text())
    assert meta["limits"] == "supplied"
    assert meta["sources"] == {
        n: hashlib.sha256((out / n).read_bytes()).hexdigest()
        for n in ("bars.parquet", "calendar.csv", "benchmark.csv")
    }
    with pytest.raises(FileExistsError):
        prepare_market(CODES, START, END, out, api=Quotes())


@pytest.mark.parametrize(
    "bad",
    [
        "trade_cal",
        "index_daily",
        "daily",
        "stk_limit",
        "stock_st",
        "suspend_d",
        "partial",
        "amount",
        "future",
    ],
)
def test_incomplete_market_not_published(tmp_path, bad):
    out = tmp_path / "market"
    with pytest.raises(ValueError):
        prepare_market(CODES, START, END, out, api=Quotes(bad))
    assert not out.exists()


def test_tushare_client_sanitizes_failure_and_closes(monkeypatch):
    requests = pytest.importorskip("requests")
    monkeypatch.setenv("TUSHARE_TOKEN", "unit-test-secret")
    log = []

    class Session:
        def post(self, url, **kwargs):
            assert url.startswith("https://") and not kwargs["allow_redirects"]
            log.append(kwargs["json"]["api_name"])
            return type(
                "Reply",
                (),
                dict(
                    status_code=200,
                    json=lambda self: {"code": 400, "msg": "unit-test-secret"},
                ),
            )()

        def close(self):
            log.append("closed")

    monkeypatch.setattr(requests, "Session", Session)
    with pytest.raises(RuntimeError) as exc, TushareClient() as client:
        client.query("trade_cal", fields="is_open")
    assert "unit-test-secret" not in str(exc.value) and log == ["trade_cal", "closed"]


def test_later_limit_page_includes_required_symbol(tmp_path):
    class Paged(Quotes):
        def query(self, endpoint, **kw):
            if endpoint == "stk_limit":
                if kw["offset"] == 0:
                    return pd.DataFrame(
                        dict(
                            ts_code=[
                                f"{i:06}.SZ" for i in range(10000, 10000 + kw["limit"])
                            ],
                            trade_date=kw["trade_date"],
                            pre_close=10,
                            up_limit=11,
                            down_limit=9,
                        )
                    )
                assert kw["offset"] == 5800
            return super().query(endpoint, **kw)

    out = tmp_path / "market"
    prepare_market(CODES, START, END, out, api=Paged())
    assert len(table(out / "bars.parquet")) == 6
