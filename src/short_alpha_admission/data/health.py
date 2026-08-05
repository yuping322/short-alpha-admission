"""Data-health checks shared by release publication and paper preflight.

This module belongs to the data boundary: it checks whether the current
date-scoped inputs exist and are point-in-time usable.  It deliberately does
not import paper execution code.
"""
from __future__ import annotations

import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.contracts import canonical_dataset_id


_STATIC_DATASETS = {"stock_basic", "universe_csi1000"}
_EVENT_DATASETS = {"lhb_detail_summary"}
_PIT_ASOF_DATASETS = {
    "fina_indicator": "pub_date",
    "universe_csi1000_pit": "snapshot_date",
}


def source_health(provider, cards, date: str, *, event_missing_status: str = "BLOCK") -> pd.DataFrame:
    """Check every source needed by the supplied cards for one trade date."""
    as_of = pd.Timestamp(date)
    codes = provider.universe("csi1000", date)
    rows: list[dict[str, object]] = []

    def event_receipt(dataset_id: str) -> dict[str, object] | None:
        lookup = getattr(provider, "publication_receipt", None)
        if lookup is None:
            return None
        try:
            receipt = lookup(dataset_id, trade_date=date)
        except TypeError:
            receipt = lookup(dataset_id)
        return receipt if isinstance(receipt, dict) else None

    for card in cards:
        for item in card.data_sources:
            logical = str(item.get("logical_name", ""))
            dataset_id = canonical_dataset_id(logical)
            if not dataset_id:
                continue
            request_start = (
                (as_of - pd.Timedelta(days=550)).strftime("%Y-%m-%d")
                if dataset_id in _PIT_ASOF_DATASETS else date
            )
            request = DataRequest.build(
                start=request_start,
                end=date,
                stock_codes=codes if dataset_id in {
                    "stock_daily", "daily_basic", "moneyflow", "stk_limit",
                    "industry_pit", "fina_indicator",
                } else None,
            )
            try:
                frame = provider.read(dataset_id, request)
                is_event = dataset_id in _EVENT_DATASETS
                is_static = dataset_id in _STATIC_DATASETS
                is_pit_asof = dataset_id in _PIT_ASOF_DATASETS
                if is_static:
                    status, reason = "PASS", "static_or_snapshot_source"
                elif is_event:
                    receipt = event_receipt(dataset_id)
                    receipt_date = str(receipt.get("trade_date", ""))[:10] if receipt else None
                    receipt_status = str(receipt.get("status", "")) if receipt else ""
                    if receipt_date != date or receipt_status not in {"PASS", "WARN"}:
                        status, reason = event_missing_status, "event_source_unconfirmed_or_stale"
                    elif frame.empty:
                        status, reason = "PASS", "event_source_checked_no_rows"
                    else:
                        max_date = pd.to_datetime(frame["trade_date"], errors="coerce").max()
                        status = "PASS" if pd.notna(max_date) and max_date >= as_of else event_missing_status
                        reason = (
                            "event_source_current_receipt_and_rows"
                            if status == "PASS" else "event_source_receipt_but_rows_stale"
                        )
                elif is_pit_asof:
                    date_column = _PIT_ASOF_DATASETS[dataset_id]
                    if frame.empty or date_column not in frame.columns:
                        available = frame
                    else:
                        publish_dates = pd.to_datetime(frame[date_column], errors="coerce")
                        available = frame.loc[publish_dates.le(as_of)].copy()
                        if dataset_id == "universe_csi1000_pit" and not available.empty:
                            latest = pd.to_datetime(available[date_column], errors="coerce").max()
                            available = available.loc[
                                pd.to_datetime(available[date_column], errors="coerce").eq(latest)
                            ]
                    covered = available["stock_code"].nunique() if "stock_code" in available else 0
                    coverage = covered / len(codes) if codes else 0.0
                    if not len(available):
                        status, reason = "BLOCK", "no_pit_rows_as_of_trade_date"
                    elif coverage < 0.95:
                        status, reason = "BLOCK", f"pit_coverage_below_95pct:{coverage:.3f}"
                    else:
                        status, reason = "PASS", f"pit_asof_coverage:{coverage:.3f}"
                elif frame.empty:
                    status, reason = "BLOCK", "no_rows_for_trade_date"
                else:
                    max_date = pd.to_datetime(frame["trade_date"], errors="coerce").max()
                    status = "PASS" if pd.notna(max_date) and max_date >= as_of else "BLOCK"
                    reason = "current_trade_date_present" if status == "PASS" else "source_stale"
                rows.append({
                    "strategy_id": card.strategy_id, "dataset_id": dataset_id,
                    "logical_name": logical, "trade_date": date, "status": status,
                    "reason": reason, "row_count": int(len(frame)),
                })
            except Exception as exc:
                rows.append({
                    "strategy_id": card.strategy_id, "dataset_id": dataset_id,
                    "logical_name": logical, "trade_date": date, "status": "BLOCK",
                    "reason": f"read_error:{type(exc).__name__}", "row_count": 0,
                })
    return pd.DataFrame(rows)


__all__ = ["source_health"]
