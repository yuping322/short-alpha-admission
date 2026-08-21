from pathlib import Path

import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission_extensions.data_sources.local_tushare import LocalTushareProvider


def test_fina_indicator_uses_latest_revision_known_by_request_end(tmp_path: Path) -> None:
    source = tmp_path / "tushare" / "fina_indicator"
    source.mkdir(parents=True)
    pd.DataFrame({
        "stock_code": ["sz.000001", "sz.000001"],
        "pub_date": pd.to_datetime(["2026-04-01", "2026-05-01"]),
        "stat_date": pd.to_datetime(["2025-12-31", "2025-12-31"]),
        "roe_waa": [8.0, 9.0],
        "netprofit_yoy": [10.0, 12.0],
        "ocf_to_profit": [80.0, 90.0],
        "grossprofit_margin": [20.0, 21.0],
    }).to_parquet(source / "sz_000001.parquet", index=False)
    provider = LocalTushareProvider(tmp_path)

    original = provider.read(
        "fina_indicator",
        DataRequest.build(
            start="2025-01-01", end="2026-04-15", stock_codes=["sz.000001"],
        ),
    )
    revised = provider.read(
        "fina_indicator",
        DataRequest.build(
            start="2025-01-01", end="2026-05-15", stock_codes=["sz.000001"],
        ),
    )

    assert len(original) == 1
    assert original.iloc[0]["roe_waa"] == 8.0
    assert len(revised) == 1
    assert revised.iloc[0]["roe_waa"] == 9.0
