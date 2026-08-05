from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


@dataclass(frozen=True)
class Validation:
    status: str
    reason: str
    row_count: int
    symbol_count: int


KEYS = {
    "stock_daily": ["stock_code", "trade_date"],
    "stk_limit": ["stock_code", "trade_date"],
    "daily_basic": ["stock_code", "trade_date"],
    "moneyflow": ["stock_code", "trade_date"],
    "benchmark_csi1000": ["trade_date"],
    "trade_calendar": ["exchange", "trade_date"],
    "option_pcr": ["trade_date", "option_symbol"],
    "e5c_factor_cache": ["stock_code", "trade_date"],
    "industry_pit": ["stock_code", "trade_date"],
    "lhb_detail_summary": ["stock_code", "trade_date", "event_id"],
}


def validate(dataset_id: str, frame: pd.DataFrame, trade_date: str) -> Validation:
    if frame.empty:
        if dataset_id == "lhb_detail_summary":
            # An event feed has been queried successfully but may have no
            # qualifying exchange events.  DailyRefresh records the source
            # receipt so the LHB sleeve can distinguish this from a stale feed.
            return Validation("WARN", "confirmed_no_event_rows", 0, 0)
        return Validation("BLOCK", "empty_source_response", 0, 0)
    keys = KEYS[dataset_id]
    if set(keys) - set(frame.columns):
        return Validation("BLOCK", "missing_primary_key", len(frame), 0)
    if frame[keys].isna().any().any() or frame.duplicated(keys).any():
        return Validation("BLOCK", "invalid_or_duplicate_primary_key", len(frame), 0)
    target = pd.Timestamp(trade_date)
    dates = pd.to_datetime(frame["trade_date"], errors="coerce")
    if dataset_id == "trade_calendar":
        opens = pd.to_numeric(frame["is_open"], errors="coerce").eq(1)
        if not (dates.eq(target) & opens).any():
            return Validation("BLOCK", "target_open_session_missing", len(frame), 0)
        if not (dates.gt(target) & opens).any():
            return Validation("BLOCK", "future_open_session_missing", len(frame), 0)
        return Validation("PASS", "validated", len(frame), 0)
    if not dates.eq(target).all():
        return Validation("BLOCK", "response_contains_wrong_trade_date", len(frame), 0)
    if dataset_id == "stock_daily":
        if (pd.to_numeric(frame["close"], errors="coerce") <= 0).any() or (pd.to_numeric(frame["high"], errors="coerce") < pd.to_numeric(frame["low"], errors="coerce")).any():
            return Validation("BLOCK", "invalid_ohlc", len(frame), frame["stock_code"].nunique())
    if dataset_id == "stk_limit":
        if (pd.to_numeric(frame["up_limit"], errors="coerce") <= pd.to_numeric(frame["down_limit"], errors="coerce")).any():
            return Validation("BLOCK", "invalid_price_limits", len(frame), frame["stock_code"].nunique())
    if dataset_id == "benchmark_csi1000" and not pd.to_numeric(frame["daily_return"], errors="coerce").notna().all():
        return Validation("BLOCK", "invalid_benchmark_return", len(frame), 0)
    if dataset_id == "option_pcr" and not pd.to_numeric(frame["pcr_volume"], errors="coerce").notna().any():
        return Validation("BLOCK", "invalid_pcr_volume", len(frame), 0)
    if dataset_id == "e5c_factor_cache":
        expected = {"factor_basis_mom_ic", "factor_basis_mtrend_lowvol", "factor_basis_ic_sma20"}
        if expected - set(frame.columns):
            return Validation("BLOCK", "missing_e5c_factor_columns", len(frame), frame["stock_code"].nunique())
    if dataset_id == "industry_pit" and frame.get("industry_l2", pd.Series(dtype=str)).isna().any():
        return Validation("BLOCK", "missing_industry_membership", len(frame), frame["stock_code"].nunique())
    return Validation("PASS", "validated", len(frame), int(frame["stock_code"].nunique()) if "stock_code" in frame else 0)
