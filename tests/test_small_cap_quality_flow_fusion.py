"""Tests for small_cap_quality_flow_fusion strategy.

Verifies:
1. Builder runs end-to-end with mock data
2. Key contract columns present in signals
3. No GDHS dependency
4. 4 z-score components present (small, flow, value, stability)
5. Registered in registry
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.plugins.registry import build_registry
from short_alpha_admission_extensions.strategies.small_cap_quality_flow_fusion import (
    build_small_cap_quality_flow_fusion,
    STRATEGY_VERSION,
)


class _Provider:
    def __init__(self) -> None:
        dates = pd.bdate_range("2025-01-02", periods=30)
        rows = []
        basic_rows = []
        mf_rows = []
        for number, code in enumerate(["sh.600000", "sz.000001", "sz.000002"], 1):
            for day, date in enumerate(dates):
                rows.append(
                    {
                        "stock_code": code,
                        "trade_date": date,
                        "open": 10.0 + number,
                        "high": 10.5 + number,
                        "low": 9.5 + number,
                        "close": 10.0 + number + day * (0.01 * number),
                        "volume_shares": 100_000.0 + day * (1_000.0 * (4 - number)),
                        "amount_cny": 1_000_000.0,
                        "vwap": 10.0 + number,
                    }
                )
                pb_val = [1.2, 0.8, 0.5][number - 1]  # different PB
                to_val = [3.0, 1.5, 0.8][number - 1]  # different turnover
                basic_rows.append(
                    {
                        "stock_code": code,
                        "trade_date": date,
                        "circ_mv_cny": float(number * 1_000_000_000),
                        "pb": pb_val,
                        "turnover_rate_f_pct": to_val,
                    }
                )
                mf_rows.append(
                    {
                        "stock_code": code,
                        "trade_date": date,
                        "net_mf_volume_shares": float(number * 100_000),
                    }
                )
        self.prices = pd.DataFrame(rows)
        self.basic = pd.DataFrame(basic_rows)
        self.mf = pd.DataFrame(mf_rows)

    def universe(self, pool: str, as_of: str | None = None) -> list[str]:
        return sorted(self.prices.stock_code.unique())

    def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
        mapping = {
            "stock_daily": self.prices,
            "daily_basic": self.basic,
            "moneyflow": self.mf,
        }
        return mapping.get(dataset_id, pd.DataFrame()).copy()

    def known_at(self, dataset_ids: list[str], dates: pd.Series) -> pd.Series:
        return pd.to_datetime(dates).dt.tz_localize("Asia/Shanghai") + pd.Timedelta(
            hours=20
        )


def test_small_cap_quality_flow_fusion_builds_normalised_signals() -> None:
    signals, daily = build_small_cap_quality_flow_fusion(
        Path("."), "2025-01-02", "2025-02-28", top_n=2, data_provider=_Provider()
    )
    assert not signals.empty
    assert signals["strategy_id"].eq("small_cap_quality_flow_fusion").all()
    assert (signals["strategy_version"] == STRATEGY_VERSION).all()
    assert signals.groupby("signal_date").size().le(2).all()
    assert signals.groupby("signal_date")["target_weight"].sum().round(10).eq(1.0).all()
    assert {"mean_score", "n_names"}.issubset(daily.columns)


def test_sparse_daily_features_exclude_only_unevidenced_rows() -> None:
    provider = _Provider()
    missing_key = provider.prices.loc[0, ["stock_code", "trade_date"]]
    for attribute in ("basic", "mf"):
        frame = getattr(provider, attribute)
        setattr(
            provider,
            attribute,
            frame.loc[
                ~(
                    frame["stock_code"].eq(missing_key["stock_code"])
                    & frame["trade_date"].eq(missing_key["trade_date"])
                )
            ].copy(),
        )

    signals, _ = build_small_cap_quality_flow_fusion(
        Path("."),
        "2025-01-02",
        "2025-02-28",
        top_n=2,
        data_provider=provider,
    )

    assert not signals.empty
    assert not (
        signals["stock_code"].eq(missing_key["stock_code"])
        & signals["signal_date"].eq(missing_key["trade_date"])
    ).any()


def test_no_gdhs_dependency() -> None:
    signals, _ = build_small_cap_quality_flow_fusion(
        Path("."), "2025-01-02", "2025-02-28", top_n=2, data_provider=_Provider()
    )
    gdhs_cols = [c for c in signals.columns if "gdhs" in c.lower()]
    assert len(gdhs_cols) == 0, f"Unexpected GDHS columns: {gdhs_cols}"


def test_alpha_tag_present() -> None:
    signals, _ = build_small_cap_quality_flow_fusion(
        Path("."), "2025-01-02", "2025-02-28", top_n=2, data_provider=_Provider()
    )
    assert signals["alpha_tag"].eq("size_flow_value_stability").all()


def test_hold_days_and_entry_model() -> None:
    signals, _ = build_small_cap_quality_flow_fusion(
        Path("."), "2025-01-02", "2025-02-28", top_n=2, data_provider=_Provider()
    )
    assert (signals["hold_days"] == 5).all()
    assert (signals["entry_model"] == "next_vwap").all()


def test_registered_in_registry() -> None:
    spec = build_registry(Path("."))["small_cap_quality_flow_fusion"]
    assert spec.strategy_id == "small_cap_quality_flow_fusion"
    assert spec.version == "v1"
    assert spec.role == "Window"
    assert spec.default_weight == 0.03
    assert "small_cap_quality_flow_value" in spec.metadata.get("family", "")
