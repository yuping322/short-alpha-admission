"""Gross-profitability sleeve on non-micro names.

GP/TA = (gross_margin_pct / 100) * revenue_cny / total_assets_cny.
Both revenue and total assets have to be present on a published report.
The price-to-sales filter from the source note is omitted: it is recorded
on the strategy card. This module does not call the quality-cashflow builder.
"""

from __future__ import annotations
from typing import Any

from pathlib import Path

import pandas as pd

from short_alpha_admission.market_data import DataRequest

from .jq_complement_common import (
    emit_signals,
    load_price_panel,
    rebalance_dates,
    signal_window,
    take_with_industry_cap,
    with_industry,
)

STRATEGY_ID = "gross_profitability_v1"
STRATEGY_VERSION = "v1"
HOLD_DAYS = 20
TOP_N = 30
PER_INDUSTRY = 6

_FINANCIAL_COLUMNS = ("gross_margin_pct", "revenue_cny", "total_assets_cny")


def _asof_financials(panel: pd.DataFrame, financials: pd.DataFrame) -> pd.DataFrame:
    records = financials.dropna(subset=["pub_date"]).copy()
    records["pub_date"] = pd.to_datetime(records["pub_date"]).astype("datetime64[ns]")
    if "stat_date" in records.columns:
        records["stat_date"] = pd.to_datetime(records["stat_date"], errors="coerce")
        records = records.sort_values(["stock_code", "pub_date", "stat_date"], na_position="first")
    else:
        records = records.sort_values(["stock_code", "pub_date"])
    records = records.drop_duplicates(["stock_code", "pub_date"], keep="last")
    left = panel.copy()
    left["_trade_dt"] = pd.to_datetime(left["trade_date"]).astype("datetime64[ns]")
    right = records[["stock_code", "pub_date", *_FINANCIAL_COLUMNS]].rename(columns={"pub_date": "_pub_dt"})
    right["_pub_dt"] = right["_pub_dt"].astype("datetime64[ns]")
    merged = pd.merge_asof(
        left.sort_values(["_trade_dt", "stock_code"]),
        right.sort_values(["_pub_dt", "stock_code"]),
        left_on="_trade_dt",
        right_on="_pub_dt",
        by="stock_code",
        direction="backward",
    )
    return merged.drop(columns=["_trade_dt", "_pub_dt"])


def _low_positive(frame: pd.DataFrame, column: str, quantile: float) -> pd.DataFrame:
    values = pd.to_numeric(frame[column], errors="coerce")
    positive = values.gt(0)
    threshold = values.where(positive).groupby(frame["trade_date"]).transform(lambda series: series.quantile(quantile))
    return frame.loc[positive & values.le(threshold)].copy()


def build_gross_profitability(
    root: Path,
    start: str,
    end: str | None,
    *,
    data_provider: Any,
    top_n: int = TOP_N,
    per_industry: int = PER_INDUSTRY,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    del root, kwargs
    panel, request = load_price_panel(
        data_provider, start, end, stock_codes=None, lookback_days=40, require_basics=True,
    )
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    missing_prices = [column for column in ("pe_ttm", "pb", "circ_mv_cny") if column not in panel.columns]
    if "pe_ttm" in missing_prices and "pe" in panel.columns:
        panel["pe_ttm"] = panel["pe"]
        missing_prices = [column for column in missing_prices if column != "pe_ttm"]
    if missing_prices:
        raise ValueError(f"daily_basic is required; missing columns={missing_prices}")
    financials = data_provider.read("rfscore7_financials", DataRequest.build(start="2010-01-01", end=end))
    if financials is None or financials.empty:
        raise ValueError("rfscore7_financials revenue_cny and total_assets_cny are required")
    missing_financials = [column for column in ("stock_code", "pub_date", *_FINANCIAL_COLUMNS) if column not in financials.columns]
    if missing_financials:
        raise ValueError(f"rfscore7_financials is required; missing columns={missing_financials}")
    usable = financials["revenue_cny"].notna() & financials["total_assets_cny"].notna() & financials["gross_margin_pct"].notna()
    if not bool(usable.any()):
        raise ValueError("rfscore7_financials revenue_cny and total_assets_cny are required")

    panel = with_industry(panel, data_provider, request)
    panel = _asof_financials(panel, financials)
    margin = pd.to_numeric(panel["gross_margin_pct"], errors="coerce") / 100.0
    revenue = pd.to_numeric(panel["revenue_cny"], errors="coerce")
    assets = pd.to_numeric(panel["total_assets_cny"], errors="coerce")
    panel["gp_to_assets"] = margin * revenue / assets.where(assets.gt(0))
    panel = panel.loc[panel["industry_l2"].astype(str).ne("UNKNOWN")].copy()
    market_cap = pd.to_numeric(panel["circ_mv_cny"], errors="coerce")
    cap_floor = market_cap.groupby(panel["trade_date"]).transform(lambda series: series.quantile(0.20))
    panel = panel.loc[market_cap.ge(cap_floor) & panel["gp_to_assets"].notna()].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = _low_positive(panel, "pe_ttm", 0.40)
    panel = _low_positive(panel, "pb", 0.40)
    panel = signal_window(panel, start)
    panel = panel.loc[rebalance_dates(panel["trade_date"], "monthly")].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel["score"] = panel["gp_to_assets"]
    selected = pd.concat(
        [
            take_with_industry_cap(day, score_column="score", top_n=top_n, per_industry=per_industry)
            for _, day in panel.groupby("trade_date", sort=True)
        ],
        ignore_index=True,
    )
    selected["trade_date"] = pd.to_datetime(selected["trade_date"])
    return emit_signals(
        selected,
        strategy_id=STRATEGY_ID,
        version=STRATEGY_VERSION,
        hold_days=HOLD_DAYS,
        signal_type="window",
        source_artifact="local_tushare:gross_profitability",
        defect_tags="ps_filter_omitted;gp_over_assets;non_micro;unclassified_sw_dropped;external_unverified",
        beta_tag="gross_profitability",
        alpha_tag="gp_to_assets",
        provider=data_provider,
        datasets=["stock_daily", "daily_basic", "industry_pit", "rfscore7_financials"],
    )
