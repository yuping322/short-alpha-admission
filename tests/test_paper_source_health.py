from __future__ import annotations

import pandas as pd

from short_alpha_admission.data.catalog import snapshot_sources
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


def test_universe_pit_health_uses_code_intersection_not_row_count():
    class MismatchedUniverseProvider(_UniverseProvider):
        def read(self, dataset_id, request):
            if dataset_id != "universe_csi1000_pit":
                return super().read(dataset_id, request)
            return pd.DataFrame({
                "stock_code": [f"sz.{i:06d}" for i in range(20)],
                "snapshot_date": [pd.Timestamp("2026-06-30")] * 20,
                "weight": [0.05] * 20,
            })

    health = _source_health(MismatchedUniverseProvider(), [_UniverseCard()], "2026-07-17")

    row = health.iloc[0]
    assert row["status"] == "BLOCK"
    assert row["reason"] == "pit_coverage_below_95pct:0.000"


class _StCard:
    strategy_id = "e5c"
    data_sources = [{"logical_name": "st_flags_pit"}]


class _StProvider(_Provider):
    def read(self, dataset_id, request):
        assert dataset_id == "st_flags_pit"
        assert list(request.stock_codes) == self.codes
        return pd.DataFrame({
            "stock_code": self.codes,
            "trade_date": pd.to_datetime(["2026-07-17"] * len(self.codes)),
            "is_st_pit": [False] * len(self.codes),
        })


def test_st_flags_health_check_passes_explicit_universe_codes():
    health = _source_health(_StProvider(), [_StCard()], "2026-07-17")
    row = health.iloc[0]
    assert row["status"] == "PASS"
    assert row["reason"] == "current_trade_date_present"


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

    class Provider:
        carry_forward_sources = {"fina.indicator"}

        def source_files(self, _name):
            return [path]

        def source_required_columns(self, _name):
            return {"stock_code", "pub_date", "stat_date"}

    snapshot = snapshot_sources(
        tmp_path, [AliasCard()], "2026-07-23", "2026-07-23", provider=Provider(),
    )[0]

    assert snapshot.status == "WARN"
    assert "source_ends_before_run" in snapshot.issues


class _LhbCard:
    strategy_id = "lhb_overlay"
    data_sources = [{"logical_name": "lhb_detail_summary"}]


class _EmptyLhbProvider(_Provider):
    def __init__(self, receipt=None):
        super().__init__()
        self.receipt = receipt

    def read(self, dataset_id, request):
        assert dataset_id == "lhb_detail_summary"
        return pd.DataFrame(columns=["stock_code", "trade_date", "event_id", "net_buy_cny", "float_mv_cny", "inst_hint"])

    def publication_receipt(self, dataset_id):
        assert dataset_id == "lhb_detail_summary"
        return self.receipt


def test_lhb_without_a_current_source_receipt_blocks_only_lhb_sleeve():
    health = _source_health(_EmptyLhbProvider(), [_LhbCard()], "2026-07-17")
    row = health.iloc[0]
    assert (row.status, row.reason) == ("BLOCK", "event_source_unconfirmed_or_stale")


def test_lhb_confirmed_quiet_day_is_a_valid_zero_signal_outcome():
    provider = _EmptyLhbProvider({"trade_date": "2026-07-17", "status": "WARN", "row_count": 0})
    health = _source_health(provider, [_LhbCard()], "2026-07-17")
    row = health.iloc[0]
    assert (row.status, row.reason) == ("PASS", "event_source_checked_no_rows")


class _LegacyCurrentLhbProvider(_EmptyLhbProvider):
    def read(self, dataset_id, request):
        assert dataset_id == "lhb_detail_summary"
        return pd.DataFrame({
            "stock_code": ["sh.600000"], "trade_date": [pd.Timestamp("2026-07-17")],
            "event_id": ["legacy:0"], "net_buy_cny": [1.0], "float_mv_cny": [10.0], "inst_hint": [False],
        })


def test_lhb_current_rows_without_current_receipt_are_not_trusted():
    health = _source_health(_LegacyCurrentLhbProvider(), [_LhbCard()], "2026-07-17")
    row = health.iloc[0]
    assert (row.status, row.reason) == ("BLOCK", "event_source_unconfirmed_or_stale")


def test_lhb_current_rows_require_and_accept_current_receipt():
    provider = _LegacyCurrentLhbProvider({"trade_date": "2026-07-17", "status": "PASS", "row_count": 1})
    health = _source_health(provider, [_LhbCard()], "2026-07-17")
    row = health.iloc[0]
    assert (row.status, row.reason) == ("PASS", "event_source_current_receipt_and_rows")


def test_optional_data_source_warns_instead_of_blocking_when_missing_or_error():
    class _OptionalCard:
        strategy_id = "regime_continuous_allocation_v1"
        data_sources = [
            {"logical_name": "stock_daily"},
            {"logical_name": "fina_indicator", "optional": True},
        ]

    class _MissingOptionalProvider(_Provider):
        def read(self, dataset_id, request):
            if dataset_id == "stock_daily":
                return pd.DataFrame({
                    "stock_code": self.codes,
                    "trade_date": pd.to_datetime(["2026-07-17"] * len(self.codes)),
                    "close": [10.0] * len(self.codes),
                })
            if dataset_id == "fina_indicator":
                return pd.DataFrame(columns=["stock_code", "pub_date", "stat_date", "roe_waa"])
            raise AssertionError(dataset_id)

    health = _source_health(_MissingOptionalProvider(), [_OptionalCard()], "2026-07-17")
    by_ds = health.set_index("dataset_id")
    assert by_ds.loc["stock_daily", "status"] == "PASS"
    assert by_ds.loc["fina_indicator", "status"] == "WARN"
    assert str(by_ds.loc["fina_indicator", "reason"]).startswith("optional_source_unavailable:")

    class _ErrorOptionalProvider(_MissingOptionalProvider):
        def read(self, dataset_id, request):
            if dataset_id == "fina_indicator":
                raise RuntimeError("boom")
            return super().read(dataset_id, request)

    health_err = _source_health(_ErrorOptionalProvider(), [_OptionalCard()], "2026-07-17")
    by_ds_err = health_err.set_index("dataset_id")
    assert by_ds_err.loc["fina_indicator", "status"] == "WARN"
    assert by_ds_err.loc["fina_indicator", "reason"] == "optional_source_unavailable:read_error:RuntimeError"


def test_csi300_uses_latest_asof_snapshot_with_its_own_coverage():
    class Card:
        strategy_id = "csi300_low_beta_buf_v1"
        data_sources = [{"logical_name": "universe_csi300_pit"}]

    class Provider(_Provider):
        def read(self, dataset_id, request):
            assert dataset_id == "universe_csi300_pit"
            return pd.concat([
                pd.DataFrame({
                    "stock_code": [f"sh.{600000 + i}" for i in range(n)],
                    "snapshot_date": pd.Timestamp(snapshot),
                })
                for snapshot, n in [("2026-10-30", 300), ("2026-11-30", 280), ("2026-12-31", 300)]
            ], ignore_index=True)

    def check(day):
        return _source_health(Provider(), [Card()], day).iloc[0]

    assert check("2026-10-29")["status"] == "BLOCK"
    assert check("2026-11-10")["reason"] == "pit_asof_coverage:1.000"
    assert check("2026-12-16")["status"] == "BLOCK"
    assert check("2027-02-15")["reason"] == "csi300_snapshot_missing_or_stale"
