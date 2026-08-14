from __future__ import annotations

from pathlib import Path

import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.plugins.registry import build_registry
from short_alpha_admission_extensions.strategies.small_cap_div_lowvol import build_small_cap_div_lowvol


class _Provider:
    def __init__(self) -> None:
        dates = pd.bdate_range("2025-01-02", periods=30)
        rows = []
        basic = []
        for number, code in enumerate(["sh.600000", "sz.000001", "sz.000002"], 1):
            for day, date in enumerate(dates):
                rows.append({
                    "stock_code": code,
                    "trade_date": date,
                    "open": 10.0 + number,
                    "high": 10.5 + number,
                    "low": 9.5 + number,
                    "close": 10.0 + number + day * (0.01 * number),
                    "volume_shares": 100_000.0 + day * (1_000.0 * (4 - number)),
                    "amount_cny": 1_000_000.0,
                    "vwap": 10.0 + number,
                })
                basic.append({
                    "stock_code": code,
                    "trade_date": date,
                    "circ_mv_cny": float(number * 1_000_000_000),
                })
        self.prices = pd.DataFrame(rows)
        self.basic = pd.DataFrame(basic)

    def universe(self, pool: str, as_of: str | None = None) -> list[str]:
        return sorted(self.prices.stock_code.unique())

    def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
        return (self.prices if dataset_id == "stock_daily" else self.basic).copy()

    def known_at(self, dataset_ids: list[str], dates: pd.Series) -> pd.Series:
        return pd.to_datetime(dates).dt.tz_localize("Asia/Shanghai") + pd.Timedelta(hours=20)


def test_small_cap_div_lowvol_builds_normalised_signals() -> None:
    signals, daily = build_small_cap_div_lowvol(
        Path("."), "2025-01-02", "2025-02-28", top_n=2, data_provider=_Provider()
    )
    assert not signals.empty
    assert signals["strategy_id"].eq("small_cap_div_lowvol").all()
    assert signals.groupby("signal_date").size().le(2).all()
    assert signals.groupby("signal_date")["target_weight"].sum().round(10).eq(1.0).all()
    assert {"mean_score", "n_names"}.issubset(daily.columns)


def test_small_cap_div_lowvol_is_registered() -> None:
    spec = build_registry(Path("."))["small_cap_div_lowvol"]
    assert spec.version == "v1"
    assert spec.hold_days == 5
    assert spec.entry_model == "next_vwap"
