"""Adversarial PIT & Fail-Open regression tests for Audit 02 (A02-01 through A02-08)."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.data.catalog import SourceSnapshot, verify_publish_time_assumption
from short_alpha_admission.data.health import source_health
from short_alpha_admission.data.pit import validate_known_at
from short_alpha_admission.data.release import _mandatory_daily_health
from short_alpha_admission.market_data import DataContractError, DataRequest
from short_alpha_admission_extensions.data_sources.local_tushare import LocalTushareProvider
from short_alpha_admission_extensions.data_sources.refresh_validate import validate
from short_alpha_admission_extensions.strategies.factor_utils import (
    attach_adjusted_close,
    filter_tradable_pit,
    merge_pit_roe,
)
from short_alpha_admission_extensions.strategies.jq_complement_common import (
    mark_tradable_flags,
    with_industry,
)
from short_alpha_admission_extensions.strategies.quality_factors import merge_quality_into_panel


# ---------------------------------------------------------------------------
# A02-01: fina_indicator pub_date < stat_date filter & older-period regression
# ---------------------------------------------------------------------------

def test_a02_01_fina_indicator_drops_pub_before_stat_and_prevents_period_regression(tmp_path: Path) -> None:
    """_fina_indicator drops pub_date < stat_date; merge_quality_into_panel prevents older-period overwrite."""
    fina_dir = tmp_path / "data" / "tushare" / "fina_indicator"
    fina_dir.mkdir(parents=True)
    pd.DataFrame([
        # Q1 original filing
        {"ts_code": "600001.SH", "pub_date": "20250420", "stat_date": "20250331", "roe_waa": 10.0, "netprofit_yoy": 15.0, "ocf_to_profit": 1.1},
        # Q2 original filing
        {"ts_code": "600001.SH", "pub_date": "20250820", "stat_date": "20250630", "roe_waa": 14.0, "netprofit_yoy": 20.0, "ocf_to_profit": 1.2},
        # Q1 restatement published AFTER Q2
        {"ts_code": "600001.SH", "pub_date": "20250901", "stat_date": "20250331", "roe_waa": 6.0, "netprofit_yoy": 5.0, "ocf_to_profit": 0.5},
        # Invalid pub_date < stat_date row (must be dropped)
        {"ts_code": "600001.SH", "pub_date": "20250201", "stat_date": "20241231", "roe_waa": 9.0, "netprofit_yoy": 9.0, "ocf_to_profit": 1.0},
        {"ts_code": "600001.SH", "pub_date": "20250201", "stat_date": "20250930", "roe_waa": 99.0, "netprofit_yoy": 99.0, "ocf_to_profit": 9.9},
    ]).to_parquet(fina_dir / "sh_600001.parquet", index=False)

    provider = LocalTushareProvider(tmp_path)
    fina = provider.read("fina_indicator", DataRequest.build("2025-01-01", "2025-10-01", ["sh.600001"]))

    # Invalid pub_date < stat_date row (stat_date=2025-09-30, pub_date=2025-02-01) must be dropped
    assert (pd.to_datetime(fina["pub_date"]) >= pd.to_datetime(fina["stat_date"])).all()

    panel = pd.DataFrame({
        "stock_code": ["sh.600001", "sh.600001"],
        "trade_date": pd.to_datetime(["2025-08-25", "2025-09-10"]),
    })
    merged = merge_quality_into_panel(
        panel, provider, DataRequest.build("2025-01-01", "2025-10-01", ["sh.600001"]), required_columns=("roe_waa",),
    )
    by_date = dict(zip(merged["trade_date"], merged["roe_waa"], strict=True))
    assert by_date[pd.Timestamp("2025-08-25")] == pytest.approx(14.0)
    # On 2025-09-10, Q1 restatement (stat=2025-03-31) must NOT overwrite newer Q2 (stat=2025-06-30)
    assert by_date[pd.Timestamp("2025-09-10")] == pytest.approx(14.0)


def test_a02_01_merge_pit_roe_does_not_regress_to_older_period() -> None:
    """merge_pit_roe must not let a later restatement of an older quarter overwrite a newer quarter."""
    class _StubProvider:
        def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
            assert dataset_id == "fina_indicator"
            return pd.DataFrame([
                {"stock_code": "sh.600001", "pub_date": "2025-04-20", "stat_date": "2025-03-31", "roe": 10.0},
                {"stock_code": "sh.600001", "pub_date": "2025-08-20", "stat_date": "2025-06-30", "roe": 15.0},
                {"stock_code": "sh.600001", "pub_date": "2025-09-01", "stat_date": "2025-03-31", "roe": 5.0},
            ])

    panel = pd.DataFrame({
        "stock_code": ["sh.600001", "sh.600001", "sh.600001"],
        "trade_date": pd.to_datetime(["2025-05-10", "2025-08-25", "2025-09-10"]),
    })
    out = merge_pit_roe(panel, _StubProvider(), "2025-01-01", "2025-10-01", strategy_id="test_strat")
    by_date = dict(zip(out["trade_date"], out["roe_pit"], strict=True))
    assert by_date[pd.Timestamp("2025-05-10")] == pytest.approx(10.0)
    assert by_date[pd.Timestamp("2025-08-25")] == pytest.approx(15.0)
    assert by_date[pd.Timestamp("2025-09-10")] == pytest.approx(15.0)


# ---------------------------------------------------------------------------
# A02-02: validate_known_at source_ann_date/pub_date & paper/main.py gate
# ---------------------------------------------------------------------------

def test_a02_02_validate_known_at_catches_future_source_ann_and_omitted_decision() -> None:
    """validate_known_at must flag future source_ann_date/pub_date and not self-compare decision_at."""
    signals = pd.DataFrame([{
        "strategy_id": "s1",
        "strategy_version": "v1",
        "signal_date": pd.Timestamp("2026-08-15"),
        "stock_code": "sh.600001",
        "known_at": "2026-08-15T15:00:00+08:00",
        "source_ann_date": "2026-08-20",
    }])
    violations = validate_known_at(signals)
    assert not violations.empty
    assert "PIT_SOURCE_AFTER_SIGNAL_DATE" in set(violations["rule_id"])

    future_known = pd.DataFrame([{
        "strategy_id": "s1",
        "strategy_version": "v1",
        "signal_date": pd.Timestamp("2026-08-15"),
        "stock_code": "sh.600001",
        "known_at": "2026-08-16T15:00:00+08:00",
    }])
    v2 = validate_known_at(future_known)
    assert "PIT_KNOWN_AFTER_DECISION" in set(v2["rule_id"])


def test_a02_02_paper_main_imports_and_enforces_validate_known_at() -> None:
    """paper/main.py must enforce validate_known_at on generated signals."""
    import inspect
    from short_alpha_admission.paper import main as paper_main

    src = inspect.getsource(paper_main.run_paper_daily)
    assert "validate_known_at(" in src


# ---------------------------------------------------------------------------
# A02-03: verify_publish_time_assumption date_max & jq_complement_common PIT
# ---------------------------------------------------------------------------

def test_a02_03_verify_publish_time_assumption_anchors_to_date_max() -> None:
    """Fetching 2026-08-10 data on 2026-08-15 16:30 CST must NOT be verified."""
    snap = SourceSnapshot(
        logical_name="stock_daily",
        paths=(),
        file_count=1,
        byte_count=100,
        date_min="2026-08-01",
        date_max="2026-08-10",
        fingerprint="abc",
        status="PASS",
        issues=(),
        known_at_policy="T_CLOSE",
        unit_contract=None,
        actual_fetch_ts="2026-08-15T16:30:00+08:00",
    )
    res = verify_publish_time_assumption(snap)
    assert res["verified"] is False
    assert res["status"] == "assumed_unverified"
    assert res["hours_after_close"] > 24.0


def test_a02_03_jq_complement_with_industry_and_mark_tradable_use_pit() -> None:
    """with_industry must bound end date; mark_tradable_flags must prefer st_flags_pit."""
    captured_requests: list[tuple[str, DataRequest]] = []

    class _Provider:
        def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
            captured_requests.append((dataset_id, request))
            if dataset_id == "industry_pit":
                return pd.DataFrame({
                    "stock_code": ["sh.600001"],
                    "trade_date": [pd.Timestamp("2026-08-10")],
                    "industry_l2": ["银行"],
                })
            if dataset_id == "st_flags_pit":
                return pd.DataFrame({
                    "stock_code": ["sh.600001", "sh.600001"],
                    "trade_date": pd.to_datetime(["2026-08-10", "2026-08-11"]),
                    "is_st_pit": [True, False],
                })
            if dataset_id == "stock_basic":
                return pd.DataFrame({
                    "stock_code": ["sh.600001"],
                    "is_st_static": [False],
                })
            raise DataContractError(f"unsupported {dataset_id}")

    panel = pd.DataFrame({
        "stock_code": ["sh.600001", "sh.600001"],
        "trade_date": pd.to_datetime(["2026-08-10", "2026-08-11"]),
        "amount_cny": [1e7, 1e7],
    })
    with_industry(panel.iloc[:1].copy(), _Provider(), DataRequest.build("2026-08-10", "2026-08-10"))
    first_ind_req = [req for ds, req in captured_requests if ds == "industry_pit"][0]
    assert first_ind_req.end == "2026-08-10"

    flagged = mark_tradable_flags(panel, _Provider())
    st_by_date = dict(zip(flagged["trade_date"], flagged["is_st"], strict=True))
    assert st_by_date[pd.Timestamp("2026-08-10")] is True
    assert st_by_date[pd.Timestamp("2026-08-11")] is False


# ---------------------------------------------------------------------------
# A02-04: attach_adjusted_close NaN pct_change fallback
# ---------------------------------------------------------------------------

def test_a02_04_attach_adjusted_close_does_not_fabricate_split_crash_on_nan_pct_change() -> None:
    """When pct_change is present but NaN on an ex-rights day, do NOT fall back to raw_ret (-50%)."""
    panel = pd.DataFrame({
        "stock_code": ["sh.600001"] * 3,
        "trade_date": pd.to_datetime(["2026-08-10", "2026-08-11", "2026-08-12"]),
        "close": [20.0, 10.0, 10.2],       # 2-for-1 split on 2026-08-11
        "pct_change": [1.0, np.nan, 2.0],  # missing pct_change on ex-rights day
    })
    out = attach_adjusted_close(panel)
    assert pd.isna(out.loc[1, "adj_ret1"])
    assert out.loc[1, "adj_close"] == pytest.approx(20.0)


# ---------------------------------------------------------------------------
# A02-05: refresh_validate NaN bypass
# ---------------------------------------------------------------------------

def test_a02_05_refresh_validate_blocks_nan_ohlc_and_price_limits() -> None:
    """All-NaN OHLC or price limits must be BLOCKED, never PASS."""
    nan_daily = pd.DataFrame({
        "stock_code": ["sh.600001"],
        "trade_date": [pd.Timestamp("2026-08-15")],
        "open": [np.nan], "high": [np.nan], "low": [np.nan], "close": [np.nan],
    })
    res_daily = validate("stock_daily", nan_daily, "2026-08-15")
    assert res_daily.status == "BLOCK"
    assert res_daily.reason == "invalid_ohlc"

    nan_limit = pd.DataFrame({
        "stock_code": ["sh.600001"],
        "trade_date": [pd.Timestamp("2026-08-15")],
        "up_limit": [np.nan], "down_limit": [np.nan],
    })
    res_limit = validate("stk_limit", nan_limit, "2026-08-15")
    assert res_limit.status == "BLOCK"
    assert res_limit.reason == "invalid_price_limits"


# ---------------------------------------------------------------------------
# A02-06: health.py empty static & all-NaN fina_indicator; release.py NaN checks
# ---------------------------------------------------------------------------

def test_a02_06_health_blocks_empty_static_and_all_nan_fina_indicator() -> None:
    """Empty static source and all-NaN fina_indicator must BLOCK in source_health."""
    class _FakeCard:
        strategy_id = "s_test"
        data_sources = [
            {"logical_name": "stock_basic", "dataset_id": "stock_basic", "optional": False},
            {"logical_name": "fina_indicator", "dataset_id": "fina_indicator", "optional": False},
        ]

    class _FakeProvider:
        def universe(self, name: str, date: str) -> list[str]:
            return ["sh.600001"]

        def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
            if dataset_id == "stock_basic":
                return pd.DataFrame(columns=["stock_code", "name", "list_date"])
            if dataset_id == "fina_indicator":
                return pd.DataFrame([{
                    "stock_code": "sh.600001",
                    "pub_date": pd.Timestamp("2026-08-01"),
                    "stat_date": pd.Timestamp("2026-06-30"),
                    "roe_waa": np.nan,
                    "netprofit_yoy": np.nan,
                    "ocf_to_profit": np.nan,
                }])
            return pd.DataFrame()

    health_df = source_health(_FakeProvider(), [_FakeCard()], "2026-08-15")
    status_by_ds = dict(zip(health_df["dataset_id"], health_df["status"], strict=True))
    assert status_by_ds["stock_basic"] == "BLOCK"
    assert status_by_ds["fina_indicator"] == "BLOCK"


def test_a02_06_mandatory_daily_health_blocks_nan_benchmark_return() -> None:
    """_mandatory_daily_health must BLOCK when benchmark_csi1000/option_pcr/daily_basic are NaN."""
    class _Provider:
        def universe(self, name: str, date: str) -> list[str]:
            return ["sh.600001"]

        def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
            d = pd.Timestamp("2026-08-15")
            if dataset_id == "trade_calendar":
                return pd.DataFrame({"exchange": ["SSE"], "trade_date": [d], "is_open": [1]})
            if dataset_id == "stock_daily":
                return pd.DataFrame({
                    "stock_code": ["sh.600001"], "trade_date": [d],
                    "open": [10.0], "high": [10.5], "low": [9.8], "close": [10.2],
                    "volume_shares": [1000.0], "amount_cny": [10000.0], "pct_change": [2.0],
                })
            if dataset_id == "stk_limit":
                return pd.DataFrame({"stock_code": ["sh.600001"], "trade_date": [d], "up_limit": [11.0], "down_limit": [9.0]})
            if dataset_id == "st_flags_pit":
                return pd.DataFrame({"stock_code": ["sh.600001"], "trade_date": [d], "is_st_pit": [False]})
            if dataset_id == "daily_basic":
                return pd.DataFrame({"stock_code": ["sh.600001"], "trade_date": [d], "circ_mv_cny": [1e9], "turnover_rate_f_pct": [1.0], "pb": [np.nan]})
            if dataset_id == "moneyflow":
                return pd.DataFrame({"stock_code": ["sh.600001"], "trade_date": [d], "net_mf_amount_cny": [100.0]})
            if dataset_id == "benchmark_csi1000":
                return pd.DataFrame({"trade_date": [d], "close": [5000.0], "daily_return": [np.nan]})
            if dataset_id == "option_pcr":
                return pd.DataFrame({"trade_date": [d], "option_symbol": ["510050"], "pcr_volume": [np.nan]})
            return pd.DataFrame()

    df = _mandatory_daily_health(_Provider(), "2026-08-15")
    by_ds = dict(zip(df["dataset_id"], df["status"], strict=True))
    assert by_ds["benchmark_csi1000"] == "BLOCK"
    assert by_ds["option_pcr"] == "BLOCK"
    assert by_ds["daily_basic"] == "BLOCK"


# ---------------------------------------------------------------------------
# A02-07: st_flags_pit Fail-Open (except Exception + fillna(False))
# ---------------------------------------------------------------------------

def test_a02_07_filter_tradable_pit_fails_closed_on_io_error_and_missing_st_rows() -> None:
    """filter_tradable_pit must not swallow OSError and must exclude missing ST rows when dense st_flags_pit is present."""
    panel = pd.DataFrame({
        "stock_code": ["sh.600001", "sh.600002"],
        "trade_date": pd.to_datetime(["2026-08-15", "2026-08-15"]),
        "volume_shares": [1000.0, 1000.0],
    })

    class _BrokenIOProvider:
        def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
            raise OSError("corrupt st_flags_pit parquet")

    with pytest.raises(OSError, match="corrupt st_flags_pit"):
        filter_tradable_pit(panel, _BrokenIOProvider(), "2026-08-15", "2026-08-15")

    class _PartialSTProvider:
        def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
            return pd.DataFrame({
                "stock_code": ["sh.600001"],
                "trade_date": [pd.Timestamp("2026-08-15")],
                "is_st_pit": [False],
            })

    filtered = filter_tradable_pit(panel, _PartialSTProvider(), "2026-08-15", "2026-08-15")
    assert filtered["stock_code"].tolist() == ["sh.600001"]


# ---------------------------------------------------------------------------
# A02-08: industry_pit unbounded stale carry-forward & gdhs_daily PIT assertion
# ---------------------------------------------------------------------------

def test_a02_08_industry_pit_blocks_multi_year_stale_carry_forward(tmp_path: Path) -> None:
    """A 5-year-old industry snapshot must not be silently stamped as fresh on point request."""
    directory = tmp_path / "data" / "industry_pit"
    directory.mkdir(parents=True)
    pd.DataFrame({
        "trade_date": [pd.Timestamp("2021-01-05")],
        "stock_code": ["600000.SH"],
        "ts_code": ["600000.SH"],
        "industry": ["银行"],
        "l2_name": ["银行"],
    }).to_parquet(directory / "sw2021_membership_daily.parquet", index=False)
    provider = LocalTushareProvider(tmp_path)
    result = provider.read("industry_pit", DataRequest.build("2026-08-15", "2026-08-15", ["sh.600000"]))
    assert result.empty


def test_a02_08_gdhs_daily_rejects_future_source_ann_date(tmp_path: Path) -> None:
    """gdhs_daily must raise DataContractError if source_ann_date > trade_date."""
    tushare_dir = tmp_path / "data" / "tushare"
    tushare_dir.mkdir(parents=True)
    pd.DataFrame([{
        "stock_code": "sh.600001",
        "trade_date": pd.Timestamp("2026-08-10"),
        "source_ann_date": pd.Timestamp("2026-08-20"),
        "source_end_date": pd.Timestamp("2026-07-31"),
        "gdhs_count_current": 50000.0,
        "gdhs_change_pct": -5.0,
        "holder_number_1q": 52000.0,
        "gdhs_age_days": 10.0,
        "top10_source_ann_date": pd.NaT,
        "top10_source_end_date": pd.NaT,
        "top10_total_ratio": np.nan,
        "top10_herfindahl": np.nan,
        "top10_top1_ratio": np.nan,
    }]).to_parquet(tushare_dir / "gdhs_daily_rebuilt.parquet", index=False)

    provider = LocalTushareProvider(tmp_path)
    with pytest.raises(DataContractError, match="source_ann_date"):
        provider.read("gdhs_daily", DataRequest.build("2026-08-01", "2026-08-31", ["sh.600001"]))
