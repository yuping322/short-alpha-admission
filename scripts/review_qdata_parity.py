"""Compare unadjusted stock_daily in a published qdata v2 snapshot and LocalTushare.

    QDATA_SNAPSHOT_ID=<id> python -m scripts.review_qdata_parity \
        --qdata-root /path/to/publication --start 2026-09-10 [--end 2026-09-10]

Print JSON. Exit 0 for agreement on the observed keys, 1 for differences, 2
for unusable inputs. Agreement cannot detect dates missing from both providers
or establish independent provenance. Never repair values or permit fallback.
"""

from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.market_data.contracts import DataRequest
from short_alpha_admission_extensions.data_sources.local_tushare import (
    LocalTushareProvider,
)
from short_alpha_admission_extensions.data_sources.qdata_provider import (
    QDataProvider,
    StockDailyUnitError,
)

KEYS = ["trade_date", "stock_code"]
FIELDS = ["open", "high", "low", "close", "volume_shares", "amount_cny", "vwap"]


def _index(frame: pd.DataFrame) -> pd.DataFrame:
    if frame.empty or frame[KEYS].isna().any().any():
        raise ValueError("Empty stock_daily or missing trade_date/stock_code")
    if "adjust" in frame and not frame["adjust"].eq("none").fillna(False).all():
        raise ValueError("Expected unadjusted stock_daily")
    indexed = frame.set_index(KEYS)[FIELDS]
    if not indexed.index.is_unique:
        raise ValueError("Duplicate (trade_date, stock_code)")
    return indexed.astype(float)


def compare(local: pd.DataFrame, qdata: pd.DataFrame) -> dict:
    left, right = _index(local), _index(qdata)
    common = left.index.intersection(right.index)
    if common.empty:
        raise ValueError("No matching (trade_date, stock_code)")
    a, b = left.loc[common], right.loc[common]
    fields = {}
    mismatches = np.zeros(len(common), dtype=bool)
    for name in FIELDS:
        x, y = a[name].to_numpy(), b[name].to_numpy()
        finite = np.isfinite(x) & np.isfinite(y)
        different = ~finite | ~np.isclose(x, y, rtol=1e-9, atol=1e-6)
        mismatches |= different
        valid = finite & (x != 0)
        ratios = y[valid] / x[valid]
        fields[name] = {
            "mismatches": int(different.sum()),
            "median_qdata_over_local": float(np.median(ratios))
            if ratios.size
            else None,
        }

    only_local = len(left) - len(common)
    only_qdata = len(right) - len(common)
    dates = common.get_level_values("trade_date")
    return {
        "status": "DIFFERENT"
        if only_local or only_qdata or mismatches.any()
        else "MATCH",
        "matched_dates": int(dates.nunique()),
        "matched_keys": len(common),
        "only_local": only_local,
        "only_qdata": only_qdata,
        "mismatched_keys": int(mismatches.sum()),
        "mismatched_dates": int(dates[mismatches].nunique()),
        "fields": fields,
    }


def review(root: Path, qdata_root: Path, start: date, end: date) -> dict:
    if start > end:
        raise ValueError("start must be on or before end")
    request = DataRequest.build(start=start.isoformat(), end=end.isoformat())
    provider = QDataProvider(
        root, qdata_root=qdata_root, fallback_to_local_tushare=False
    )
    rejection = None
    try:
        qdata = provider.read("stock_daily", request)
    except StockDailyUnitError as exc:
        # Diagnostic only. Inspect the same pinned snapshot, without adding
        # rejected rows to the reader cache or exposing them to strategies.
        rejected = provider._try_read_qdata("stock_daily", request)
        if rejected is None:
            raise
        qdata = rejected[0]
        rejection = str(exc)
    evidence = provider.snapshot()
    if (
        not evidence["qdata_snapshot_id"]
        or evidence["fallback_to_local_tushare"]
        or evidence["fallback_datasets"]
        or (rejection is None and "stock_daily" not in evidence["qdata_datasets"])
    ):
        raise ValueError(
            "Expected stock_daily from a qdata v2 snapshot without fallback"
        )
    local = LocalTushareProvider(root).read("stock_daily", request)
    result = compare(local, qdata)
    if rejection:
        result["status"] = "REJECTED"
    return {
        "start": request.start,
        "end": request.end,
        "qdata_snapshot_id": evidence["qdata_snapshot_id"],
        "fallback_to_local_tushare": evidence["fallback_to_local_tushare"],
        "fallback_datasets": evidence["fallback_datasets"],
        "qdata_sources": sorted(qdata["_source"].dropna().unique().tolist())
        if "_source" in qdata
        else [],
        "provider_rejection": rejection,
        **result,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--qdata-root", type=Path, required=True)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat)
    args = parser.parse_args()
    try:
        report = review(args.root, args.qdata_root, args.start, args.end or args.start)
    except (OSError, ImportError, ValueError, KeyError, RuntimeError) as exc:
        print(json.dumps({"status": "BLOCKED", "error": str(exc)}, allow_nan=False))
        return 2
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0 if report["status"] == "MATCH" else 1


if __name__ == "__main__":
    raise SystemExit(main())
