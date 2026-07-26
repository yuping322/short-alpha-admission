from __future__ import annotations

import pandas as pd

from short_alpha_admission.data_catalog import snapshot_sources
from short_alpha_admission.paper import _source_health


class _Card:
    strategy_id = "micro_cap_core_v2"
    data_sources = [{"logical_name": "fina_indicator"}]


class _Provider:
    def __init__(self):
        self.codes = [f"sh.{i:06d}" for i in range(20)]

    def universe(self, pool, as_of=None):
        assert pool == "csi1000"
        return self.codes

    def read(self, dataset_id, request):
        assert dataset_id == "fina_indicator"
        return pd.DataFrame({
            "stock_code": self.codes,
            "pub_date": pd.to_datetime(["2026-06-30"] * len(self.codes)),
            "stat_date": pd.to_datetime(["2026-03-31"] * len(self.codes)),
            "roe_waa": [0.1] * len(self.codes),
        })


def test_quarterly_financial_source_is_checked_as_of_trade_date():
    health = _source_health(_Provider(), [_Card()], "2026-07-17")
    row = health.iloc[0]
    assert row["status"] == "PASS"
    assert str(row["reason"]).startswith("pit_asof_coverage:")


class _UniverseCard:
    strategy_id = "small_cap_div_lowvol"
    data_sources = [{"logical_name": "universe_csi1000_pit"}]


class _UniverseProvider(_Provider):
    def read(self, dataset_id, request):
        assert dataset_id == "universe_csi1000_pit"
        older = pd.DataFrame({
            "stock_code": self.codes,
            "snapshot_date": pd.to_datetime(["2026-03-31"] * len(self.codes)),
            "weight": [0.05] * len(self.codes),
        })
        latest = older.assign(snapshot_date=pd.Timestamp("2026-06-30"))
        return pd.concat([older, latest], ignore_index=True)


def test_universe_pit_source_uses_latest_snapshot_date_without_trade_date():
    health = _source_health(_UniverseProvider(), [_UniverseCard()], "2026-07-17")
    row = health.iloc[0]
    assert row["status"] == "PASS"
    assert row["reason"] == "pit_asof_coverage:1.000"


def test_financial_indicator_alias_is_a_carry_forward_pit_snapshot(tmp_path):
    path = tmp_path / "data" / "tushare" / "fina_indicator" / "sample.parquet"
    path.parent.mkdir(parents=True)
    pd.DataFrame({
        "stock_code": ["sh.600000"],
        "pub_date": [pd.Timestamp("2026-06-30")],
        "stat_date": [pd.Timestamp("2026-03-31")],
    }).to_parquet(path, index=False)

    class AliasCard:
        data_sources = [{"logical_name": "fina.indicator"}]

    snapshot = snapshot_sources(tmp_path, [AliasCard()], "2026-07-23", "2026-07-23")[0]

    assert snapshot.status == "WARN"
    assert "source_ends_before_run" in snapshot.issues
