from types import SimpleNamespace
from hashlib import sha256

import pandas as pd
import pytest

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission_extensions.admitted_panel import FACTOR, LEVEL, EvaluationPanel, assemble


def test_canonical_keys_and_rejections(tmp_path):
    day = pd.Timestamp("2025-03-03")
    df = pd.DataFrame(
        dict(
            date=day,
            symbol=["600000.SH", "000001.SZ"],
            known_at="2025-03-03T18:00:00+08:00",
            raw_close=10.0,
            raw_high=11.0,
            raw_low=9.0,
            open=20.0,
            close=20.0,
            adj_scale=2.0,
            amount=10000.0,
            vwap=20.0,
            volume=1000.0,
            industry=["a", "b"],
            eligible=[False, True],
            test=[0.1, 0.2],
        )
    )
    path = tmp_path / "m.parquet"
    df.to_parquet(path)
    with pytest.raises(ValueError, match="Changed"):
        EvaluationPanel(path, pin="a" * 64, factor_id="test")
    p = EvaluationPanel(path, pin=sha256(path.read_bytes()).hexdigest(), factor_id="test")
    request = DataRequest.build(start=day, end=day)
    prices = p.read("stock_daily", request).assign(date=day)
    feeds = {k: p.read(k, request).iloc[::-1] for k in [FACTOR, LEVEL]}
    strategy = SimpleNamespace(factor_deps=[SimpleNamespace(factor_id="test")])
    restored = assemble(prices, feeds, strategy)
    for col in ("close", "amount", "industry", "eligible", "test"):
        assert restored[col].equals(df[col])
    for bad in [
        {LEVEL: feeds[LEVEL].iloc[:1]},
        {LEVEL: feeds[LEVEL].assign(industry_l1="")},
        {FACTOR: feeds[FACTOR].assign(factor_id="wrong")},
        {FACTOR: feeds[FACTOR].assign(known_at="2025-03-03T21:00:00+08:00")},
    ]:
        with pytest.raises(ValueError):
            assemble(prices, {**feeds, **bad}, strategy)
