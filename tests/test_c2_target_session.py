"""Regression for C2 history returned without the current exchange session."""
from io import BytesIO
import json
from types import SimpleNamespace
import sys

import pandas as pd
import pytest

from short_alpha_admission_extensions.etf import overnight_c2_data as c2

DAY = "2026-12-21"


def _history(*args, **kwargs):
    return pd.DataFrame({
        "trade_date": pd.to_datetime(["2026-12-18", "2026-12-22"]),
        "open": [10., 999.], "close": [11., 999.],
    })


def test_partial_history_repaired_with_matching_fund_bars(tmp_path, monkeypatch):
    monkeypatch.setattr(c2, "_fetch_yahoo_ohlc", _history)

    def fetch(ts_code, trade_date, fields):
        assert trade_date == "20261221"
        return pd.DataFrame([[ts_code, trade_date, 12., 13.]], columns=fields.split(","))

    monkeypatch.setitem(sys.modules, "tushare", SimpleNamespace(
        pro_api=lambda *a, **kw: SimpleNamespace(fund_daily=fetch),
    ))
    info = c2.refresh_overnight_c2_inputs(tmp_path, end=DAY, token="test")
    assert info["status"] == "COMPLETE"
    assert set(info["etf_target_sources"].values()) == {"tushare_fund_daily"}
    for field, value in (("opens", 12.), ("closes", 13.)):
        panel = pd.read_parquet(c2.c2_inputs_dir(tmp_path) / f"etf_{field}.parquet")
        assert panel["trade_date"].tolist() == list(pd.to_datetime(["2026-12-18", DAY]))
        assert (panel.iloc[-1][list(c2.C2_ETF_SYMBOLS)] == value).all()


def test_tencent_exact_day_only(monkeypatch):
    rows = [["2026-12-18", "1", "2"], [DAY, "3", "4"], ["2026-12-22", "5", "6"]]
    monkeypatch.setattr(c2.urllib.request, "urlopen", lambda *a, **kw: BytesIO(
        json.dumps({"data": {"sz159915": {"day": rows}}}).encode()
    ))
    assert c2._target_etf_quote("159915.SZ", DAY, None) == (3., 4., "tencent_day")
    rows[1][2] = "NaN"
    with pytest.raises(ValueError):
        c2._target_etf_quote("159915.SZ", DAY, None)


def test_missing_one_etf_blocks_publication(tmp_path, monkeypatch):
    monkeypatch.setattr(c2, "_fetch_yahoo_ohlc", _history)

    def fetch(code, day, token):
        if code == "511360.SH":
            raise ValueError("missing")
        return 12., 13., "tencent_day"

    monkeypatch.setattr(c2, "_target_etf_quote", fetch)
    with pytest.raises(RuntimeError, match="511360.SH"):
        c2.refresh_overnight_c2_inputs(tmp_path, end=DAY)
    assert not list(c2.c2_inputs_dir(tmp_path).glob("*.parquet"))
