from types import SimpleNamespace

import pandas as pd
import pytest

from scripts.warm_spear_repurchase import warm_window
from short_alpha_admission.refresh import DailyRefresh
from short_alpha_admission_extensions.data_sources.refresh_sources import TushareDailySource


def test_repurchase_window_checks_its_own_receipts_and_resumes(tmp_path):
    days = pd.bdate_range("2025-03-03", periods=65)
    cal = tmp_path / "data/tushare/trade_cal"
    cal.mkdir(parents=True)
    pd.DataFrame({"trade_date": days, "is_open": 1}).to_parquet(cal / "all.parquet")
    calls = []

    def query(ann_date):
        calls.append(ann_date)
        if len(calls) == 2:
            raise ValueError("provider unavailable")
        if ann_date == "20250310":
            return pd.DataFrame()
        return pd.DataFrame({"ts_code": ["600000.SH"], "ann_date": [ann_date], "amount": [100]})

    source = TushareDailySource(SimpleNamespace(repurchase=query))
    refresh = DailyRefresh(tmp_path, source)
    end = days[-1].date().isoformat()
    with pytest.raises(RuntimeError, match="Repurchase source failed"):
        warm_window(tmp_path, end, refresh)
    result = warm_window(tmp_path, end, refresh)
    assert result == {"first": "2025-03-10", "last": end, "sessions": 60, "refreshed": 59, "rows": 59}
    assert warm_window(tmp_path, end, refresh)["refreshed"] == 0
    assert len(calls) == 61
    assert not (tmp_path / "var/short_alpha_review/paper").exists()
