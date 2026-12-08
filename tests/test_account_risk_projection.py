from __future__ import annotations

import pandas as pd
import pytest

from short_alpha_admission.execution.risk import project_account_intents


def test_duplicate_names_are_merged_before_single_name_cap() -> None:
    signals = pd.DataFrame({
        "strategy_id": ["a", "b", "b"],
        "stock_code": ["000001.SZ", "000001.SZ", "000002.SZ"],
        "signal_date": ["2026-09-08"] * 3,
        "target_weight": [0.5, 0.5, 0.5],
        "industry": ["bank", "bank", "tech"],
    })
    projected, summary = project_account_intents(
        signals, {"a": 0.4, "b": 0.4},
        max_total_weight=0.8, max_single_name_weight=0.25,
        max_industry_weight=0.30,
    )
    by_name = projected.groupby("stock_code")["feasible_portfolio_weight"].sum()
    assert by_name["000001.SZ"] == pytest.approx(0.25)
    assert by_name["000002.SZ"] == pytest.approx(0.20)
    assert projected.loc[projected.stock_code.eq("000001.SZ"), "risk_reason_codes"].str.contains("SINGLE_NAME_CAP").all()
    assert summary.loc[0, "feasible_weight"] == pytest.approx(0.45)
    assert summary.loc[0, "cash_weight"] == pytest.approx(0.55)


def test_projection_never_redistributes_clipped_weight() -> None:
    signals = pd.DataFrame({
        "strategy_id": ["a", "b"],
        "stock_code": ["x", "y"],
        "signal_date": ["2026-09-08"] * 2,
        "target_weight": [1.0, 1.0],
    })
    projected, _ = project_account_intents(
        signals, {"a": 0.6, "b": 0.6},
        max_total_weight=0.7, max_single_name_weight=0.5,
    )
    assert projected["feasible_portfolio_weight"].sum() == pytest.approx(0.7)
    assert (projected["feasible_portfolio_weight"] <= projected["requested_portfolio_weight"]).all()


def test_industry_cap_fails_closed_without_pit_classification() -> None:
    signals = pd.DataFrame({
        "strategy_id": ["a"], "stock_code": ["x"],
        "signal_date": ["2026-09-08"], "target_weight": [0.1],
    })
    with pytest.raises(ValueError, match="point-in-time industry"):
        project_account_intents(
            signals, {"a": 0.5}, max_total_weight=1.0,
            max_single_name_weight=0.2, max_industry_weight=0.3,
        )


def test_industry_cap_is_applied_after_name_netting() -> None:
    signals = pd.DataFrame({
        "strategy_id": ["a", "b"], "stock_code": ["x", "y"],
        "signal_date": ["2026-09-08"] * 2, "target_weight": [1.0, 1.0],
        "industry": ["tech", "tech"],
    })
    projected, summary = project_account_intents(
        signals, {"a": 0.2, "b": 0.2}, max_total_weight=1.0,
        max_single_name_weight=0.3, max_industry_weight=0.25,
    )
    assert projected["feasible_portfolio_weight"].sum() == pytest.approx(0.25)
    assert projected["risk_reason_codes"].str.contains("INDUSTRY_CAP").all()
    assert summary.loc[0, "industry_breach_count"] == 1


def test_style_bucket_cap_clips_only_matching_names_and_reports_utilization() -> None:
    import json
    from short_alpha_admission.config.runtime import StyleBucketLimit

    signals = pd.DataFrame({
        "strategy_id": ["a", "a", "b"],
        "stock_code": ["000001.SZ", "000002.SZ", "600519.SH"],
        "signal_date": ["2026-09-08"] * 3,
        "target_weight": [0.5, 0.5, 1.0],
        "circ_mv_cny": [2.0e9, 2.5e9, 500.0e9],
    })
    limits = (
        StyleBucketLimit(
            bucket_id="micro_cap",
            metric="circ_mv_cny",
            operator="lte",
            threshold=3.0e9,
            max_weight=0.25,
        ),
    )
    projected, summary = project_account_intents(
        signals, {"a": 0.4, "b": 0.3},
        max_total_weight=0.9, max_single_name_weight=0.35,
        style_bucket_limits=limits,
    )
    # Strategy a requests 0.20 + 0.20 = 0.40 in micro_cap (<=3B), clipped to 0.25 (0.125 each).
    # Strategy b requests 0.30 in large-cap, untouched (no redistribution of clipped 0.15).
    by_code = projected.set_index("stock_code")["feasible_portfolio_weight"]
    assert by_code["000001.SZ"] == pytest.approx(0.125)
    assert by_code["000002.SZ"] == pytest.approx(0.125)
    assert by_code["600519.SH"] == pytest.approx(0.30)
    assert projected.loc[projected.stock_code.eq("000001.SZ"), "risk_reason_codes"].str.contains(
        "STYLE_BUCKET_CAP:micro_cap"
    ).all()
    assert projected.loc[projected.stock_code.eq("600519.SH"), "risk_reason_codes"].eq("").all()

    assert summary.loc[0, "requested_weight"] == pytest.approx(0.70)
    assert summary.loc[0, "feasible_weight"] == pytest.approx(0.55)
    assert summary.loc[0, "style_clipped_weight"] == pytest.approx(0.15)
    assert summary.loc[0, "style_bucket_breach_count"] == 1
    assert summary.loc[0, "utilization_ratio"] == pytest.approx(0.55 / 0.70)
    exposures = json.loads(summary.loc[0, "style_bucket_exposures_json"])
    assert exposures["micro_cap"]["post_trade_total_weight"] == pytest.approx(0.25)
    assert exposures["micro_cap"]["requested_new_weight"] == pytest.approx(0.40)


def test_style_bucket_deducts_existing_holdings_and_handles_multi_bucket_overlap() -> None:
    from short_alpha_admission.config.runtime import StyleBucketLimit

    existing = pd.DataFrame({
        "stock_code": ["000099.SZ"],
        "portfolio_weight": [0.15],
        "circ_mv_cny": [2.0e9],
        "vol20": [0.20],
    })
    signals = pd.DataFrame({
        "strategy_id": ["a", "a"],
        "stock_code": ["000001.SZ", "000002.SZ"],
        "signal_date": ["2026-09-08"] * 2,
        "target_weight": [0.5, 0.5],
        "circ_mv_cny": [2.0e9, 2.5e9],
        "vol20": [0.60, 0.25],
    })
    limits = (
        StyleBucketLimit("micro_cap", "circ_mv_cny", "lte", 3.0e9, 0.25),  # remaining = 0.10
        StyleBucketLimit("high_vol", "vol20", "gte", 0.50, 0.04),          # remaining = 0.04
    )
    projected, summary = project_account_intents(
        signals, {"a": 0.4},
        max_total_weight=0.9, max_single_name_weight=0.3,
        style_bucket_limits=limits,
        existing_holdings=existing,
    )
    by_code = projected.set_index("stock_code")["feasible_portfolio_weight"]
    # Step 1 (micro_cap): 0.20 + 0.20 = 0.40 -> scaled to 0.05 + 0.05 = 0.10.
    # Step 2 (high_vol): 000001.SZ (0.05) > 0.04 -> scaled to 0.04; 000002.SZ stays 0.05.
    assert by_code["000001.SZ"] == pytest.approx(0.04)
    assert by_code["000002.SZ"] == pytest.approx(0.05)
    # Post-trade totals satisfy BOTH buckets simultaneously
    assert 0.15 + by_code["000001.SZ"] + by_code["000002.SZ"] <= 0.25 + 1e-9
    assert by_code["000001.SZ"] <= 0.04 + 1e-9
    assert summary.loc[0, "style_bucket_breach_count"] == 2
    assert "STYLE_BUCKET_CAP:micro_cap" in projected.loc[0, "risk_reason_codes"]
    assert "STYLE_BUCKET_CAP:high_vol" in projected.loc[0, "risk_reason_codes"]


def test_style_bucket_fails_closed_when_metric_missing() -> None:
    from short_alpha_admission.config.runtime import StyleBucketLimit

    signals = pd.DataFrame({
        "strategy_id": ["a"], "stock_code": ["000001.SZ"],
        "signal_date": ["2026-09-08"], "target_weight": [0.5],
    })
    limits = (StyleBucketLimit("micro_cap", "circ_mv_cny", "lte", 3.0e9, 0.25),)
    with pytest.raises(ValueError, match="point-in-time circ_mv_cny"):
        project_account_intents(
            signals, {"a": 0.5}, max_total_weight=1.0,
            max_single_name_weight=0.3, style_bucket_limits=limits,
        )


def test_attach_pit_style_metrics_from_provider() -> None:
    import numpy as np
    from short_alpha_admission.config.runtime import StyleBucketLimit
    from short_alpha_admission.execution.risk import attach_pit_style_metrics

    dates = pd.bdate_range("2026-07-01", periods=30)
    rng = np.random.default_rng(11)

    class _StubProvider:
        def read(self, dataset_id: str, request: object) -> pd.DataFrame:
            if dataset_id == "daily_basic":
                return pd.DataFrame({
                    "stock_code": ["000001.SZ", "000002.SZ"],
                    "trade_date": [dates[-1], dates[-1]],
                    "circ_mv_cny": [2.2e9, 15.0e9],
                    "turnover_rate_f_pct": [9.5, 1.8],
                    "pb": [1.5, 3.2],
                })
            if dataset_id == "stock_daily":
                rows = []
                for code, sigma in (("000001.SZ", 0.04), ("000002.SZ", 0.01)):
                    close = 10.0 * np.exp(np.cumsum(rng.normal(0.0, sigma, len(dates))))
                    for dt, px in zip(dates, close):
                        rows.append({"stock_code": code, "trade_date": dt, "close": float(px)})
                return pd.DataFrame(rows)
            raise KeyError(dataset_id)

    holdings = pd.DataFrame({
        "stock_code": ["000001.SZ", "000002.SZ"],
        "trade_date": [dates[-1], dates[-1]],
    })
    limits = (
        StyleBucketLimit("micro_cap", "circ_mv_cny", "lte", 3.0e9, 0.25),
        StyleBucketLimit("high_vol", "vol20", "gte", 0.40, 0.20),
    )
    enriched = attach_pit_style_metrics(holdings, _StubProvider(), limits)
    assert enriched["style_data_issue"].eq("").all()
    assert enriched["circ_mv_cny"].notna().all()
    assert enriched["vol20"].notna().all()
    assert enriched.loc[0, "vol20"] > enriched.loc[1, "vol20"]


def test_runtime_config_style_bucket_limits_hash_compatibility(tmp_path) -> None:
    from short_alpha_admission.config.runtime import (
        StyleBucketLimit, config_from_mapping, config_sha256,
    )

    base_raw = {
        "schema_version": "admission_config/1.1",
        "mode": "paper_daily",
        "run": {"run_id": "t", "start": "2026-01-01", "end": "2026-09-08"},
        "periods": {
            "research": ["2021-01-01", "2022-12-31"],
            "validation": ["2023-01-01", "2024-06-30"],
            "lockbox": ["2024-07-01", "2026-09-08"],
        },
        "strategies": [{"strategy_id": "s1", "allocation": 0.5}],
        "portfolio": {"capital_base_cny": 10000000, "risk_limits": {"max_total_weight": 0.8}},
    }
    cfg_none = config_from_mapping(base_raw, project_root=tmp_path)
    raw_empty = {
        **base_raw,
        "portfolio": {
            "capital_base_cny": 10000000,
            "risk_limits": {"max_total_weight": 0.8, "style_bucket_limits": []},
        },
    }
    cfg_empty = config_from_mapping(raw_empty, project_root=tmp_path)
    assert config_sha256(cfg_none) == config_sha256(cfg_empty)

    raw_with_bucket = {
        **base_raw,
        "portfolio": {
            "capital_base_cny": 10000000,
            "risk_limits": {
                "max_total_weight": 0.8,
                "style_bucket_limits": [
                    {
                        "bucket_id": "micro_cap",
                        "metric": "circ_mv_cny",
                        "operator": "lte",
                        "threshold": 3.0e9,
                        "max_weight": 0.25,
                    }
                ],
            },
        },
    }
    cfg_bucket = config_from_mapping(raw_with_bucket, project_root=tmp_path)
    assert cfg_bucket.portfolio_risk.style_bucket_limits == (
        StyleBucketLimit("micro_cap", "circ_mv_cny", "lte", 3.0e9, 0.25),
    )
    assert config_sha256(cfg_bucket) != config_sha256(cfg_none)


def test_attach_pit_style_metrics_deduplicates_provider_rows_before_vol20() -> None:
    import numpy as np
    from short_alpha_admission.config.runtime import StyleBucketLimit
    from short_alpha_admission.execution.risk import attach_pit_style_metrics

    dates = pd.bdate_range("2026-07-01", periods=25)
    close = 10.0 * np.exp(np.cumsum(np.linspace(0.005, -0.004, len(dates))))
    clean_prices = pd.DataFrame({"stock_code": "000001.SZ", "trade_date": dates, "close": close})
    # Duplicate every row to ensure deduplication happens BEFORE pct_change
    dup_prices = pd.concat([clean_prices, clean_prices], ignore_index=True)
    dup_basic = pd.DataFrame({
        "stock_code": ["000001.SZ", "000001.SZ"],
        "trade_date": [dates[-1], dates[-1]],
        "circ_mv_cny": [1.0e9, 2.5e9],
    })

    class _Provider:
        def __init__(self, px: pd.DataFrame) -> None:
            self._px = px

        def read(self, dataset_id: str, request: object) -> pd.DataFrame:
            return dup_basic if dataset_id == "daily_basic" else self._px

    holdings = pd.DataFrame({"stock_code": ["000001.SZ"], "trade_date": [dates[-1]]})
    limits = (
        StyleBucketLimit("micro_cap", "circ_mv_cny", "lte", 3.0e9, 0.25),
        StyleBucketLimit("high_vol", "vol20", "gte", 0.10, 0.20),
    )
    clean_out = attach_pit_style_metrics(holdings, _Provider(clean_prices), limits)
    dup_out = attach_pit_style_metrics(holdings, _Provider(dup_prices), limits)
    assert dup_out["style_data_issue"].eq("").all()
    assert dup_out.loc[0, "vol20"] == pytest.approx(clean_out.loc[0, "vol20"])
    assert dup_out.loc[0, "circ_mv_cny"] == pytest.approx(2.5e9)


def test_project_account_intents_validates_direct_style_bucket_limits() -> None:
    from short_alpha_admission.config.runtime import StyleBucketLimit

    signals = pd.DataFrame({
        "strategy_id": ["a"], "stock_code": ["000001.SZ"],
        "signal_date": ["2026-09-08"], "target_weight": [0.5], "circ_mv_cny": [2.0e9],
    })
    with pytest.raises(ValueError, match="unique non-empty bucket_id"):
        project_account_intents(
            signals, {"a": 0.5}, max_total_weight=1.0, max_single_name_weight=0.5,
            style_bucket_limits=(
                StyleBucketLimit("dup", "circ_mv_cny", "lte", 3.0e9, 0.2),
                StyleBucketLimit("dup", "circ_mv_cny", "lte", 5.0e9, 0.3),
            ),
        )
    with pytest.raises(ValueError, match="max_weight"):
        project_account_intents(
            signals, {"a": 0.5}, max_total_weight=1.0, max_single_name_weight=0.5,
            style_bucket_limits=(StyleBucketLimit("bad", "circ_mv_cny", "lte", 3.0e9, 0.0),),
        )


