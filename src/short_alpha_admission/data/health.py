"""Data-health checks shared by release publication and paper preflight.

This module belongs to the data boundary: it checks whether the current
date-scoped inputs exist and are point-in-time usable.  It deliberately does
not import paper execution code.
"""
from __future__ import annotations

import json
import pandas as pd

from short_alpha_admission.data import normalize_stock_code
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.contracts import canonical_dataset_id


_STATIC_DATASETS = {"stock_basic", "universe_csi1000"}
_EVENT_DATASETS = {"lhb_detail_summary", "index_rebalance_announcements_pit", "repurchase"}
_CROSS_TIMEZONE_PREOPEN_DATASETS = {"us_spy_daily_pit", "cboe_vix_daily_pit"}
_PIT_ASOF_DATASETS = {
    "fina_indicator": "pub_date",
    "financial_balance": "pub_date",
    "financial_income": "pub_date",
    "universe_csi1000_pit": "snapshot_date",
    "universe_csi500_pit": "snapshot_date",
    "universe_csi300_pit": "snapshot_date",
}


def _raw_refresh_health(provider, dataset_id: str, date: str) -> tuple[str, str] | None:
    """Validate the observation receipt behind a materialized slow PIT panel."""
    receipt_names = {
        "gdhs_daily": "gdhs_refresh_receipt.json",
        "fina_indicator": "fina_indicator_refresh_receipt.json",
    }
    if dataset_id not in receipt_names:
        return None
    data_root = getattr(provider, "data_root", None)
    if data_root is None:
        # Abstract/in-memory providers have no local raw-cache boundary.  The
        # receipt requirement applies to the production local-data provider.
        return None
    qdata_root = getattr(provider, "qdata_root", None)
    qdata_served = (
        getattr(provider, "provider_id", None) == "qdata"
        and dataset_id in getattr(provider, "_qdata_datasets", ())
    )
    if qdata_served and qdata_root is not None:
        pinned = getattr(provider, "qdata_manifest", None)
        for manifest_cand in (pinned,) if pinned else (
            qdata_root / "manifest.json",
            qdata_root / "market_data" / "manifest.json",
        ):
            if manifest_cand.is_file():
                try:
                    mpayload = json.loads(manifest_cand.read_text(encoding="utf-8"))
                except (OSError, ValueError, json.JSONDecodeError):
                    return "BLOCK", f"{dataset_id}_qdata_manifest_invalid"
                if not isinstance(mpayload, dict):
                    return "BLOCK", f"{dataset_id}_qdata_manifest_invalid"
                if mpayload.get("status") not in (None, "PASS", "COMMITTED"):
                    return "BLOCK", f"{dataset_id}_qdata_manifest_incomplete"
                obs_raw = (
                    mpayload.get("created_at")
                    or mpayload.get("generated_at")
                    or mpayload.get("updated_at")
                )
                if not obs_raw:
                    return "BLOCK", f"{dataset_id}_qdata_manifest_timestamp_missing"
                try:
                    obs_ts = pd.Timestamp(obs_raw)
                except (TypeError, ValueError):
                    return "BLOCK", f"{dataset_id}_qdata_manifest_invalid_timestamp"
                if pd.isna(obs_ts):
                    return "BLOCK", f"{dataset_id}_qdata_manifest_invalid_timestamp"
                if obs_ts.tzinfo is not None:
                    obs_ts = obs_ts.tz_convert("Asia/Shanghai").tz_localize(None)
                if obs_ts.normalize() < pd.Timestamp(date).normalize():
                    return "BLOCK", f"{dataset_id}_qdata_manifest_stale"
                return "PASS", f"{dataset_id}_qdata_observed_at:{obs_ts.isoformat()}"

        if pinned:
            return "BLOCK", f"{dataset_id}_qdata_manifest_unreadable"

    path = data_root / "tushare" / receipt_names[dataset_id]
    if not path.is_file() and qdata_root is not None:
        qreceipt = qdata_root / receipt_names[dataset_id]
        if qreceipt.is_file():
            path = qreceipt
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return "BLOCK", f"{dataset_id}_raw_refresh_receipt_missing_or_invalid"
        obs_val = payload["observed_at"]
        if not obs_val:
            return "BLOCK", f"{dataset_id}_raw_refresh_receipt_missing_or_invalid"
        observed = pd.Timestamp(obs_val)
        if pd.isna(observed):
            return "BLOCK", f"{dataset_id}_raw_refresh_receipt_missing_or_invalid"
        if observed.tzinfo is not None:
            observed = observed.tz_convert("Asia/Shanghai").tz_localize(None)
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return "BLOCK", f"{dataset_id}_raw_refresh_receipt_missing_or_invalid"
    complete = (
        payload.get("holdernumber_complete") is True
        and payload.get("top10_complete") is True
        if dataset_id == "gdhs_daily" else payload.get("complete") is True
    )
    if payload.get("status") != "PASS" or not complete:
        return "BLOCK", f"{dataset_id}_raw_refresh_incomplete"
    if observed.normalize() < pd.Timestamp(date).normalize():
        return "BLOCK", f"{dataset_id}_raw_refresh_stale"
    return "PASS", f"{dataset_id}_raw_observed_at:{observed.isoformat()}"


def source_health(provider, cards, date: str, *, event_missing_status: str = "BLOCK") -> pd.DataFrame:
    """Check every source needed by the supplied cards for one trade date."""
    as_of = pd.Timestamp(date)
    rows: list[dict[str, object]] = []
    universe_error: str | None = None
    try:
        codes = provider.universe("csi1000", date)
    except Exception as exc:
        codes = []
        universe_error = f"universe_read_error:{type(exc).__name__}"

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
            is_optional = bool(item.get("optional", False))
            dataset_id = canonical_dataset_id(logical)
            if not dataset_id:
                continue
            request_start = (
                (as_of - pd.Timedelta(days=550)).strftime("%Y-%m-%d")
                if dataset_id in _PIT_ASOF_DATASETS else (
                    (as_of - pd.Timedelta(days=10)).strftime("%Y-%m-%d")
                    if dataset_id in _CROSS_TIMEZONE_PREOPEN_DATASETS else date
                )
            )
            request = DataRequest.build(
                start=request_start,
                end=date,
                stock_codes=codes if dataset_id in {
                    "stock_daily", "daily_basic", "moneyflow", "stk_limit",
                    "industry_pit", "fina_indicator", "st_flags_pit",
                } else None,
            )
            try:
                frame = provider.read(dataset_id, request)
                is_event = dataset_id in _EVENT_DATASETS
                is_static = dataset_id in _STATIC_DATASETS
                is_pit_asof = dataset_id in _PIT_ASOF_DATASETS
                if is_static:
                    if frame.empty:
                        status, reason = "BLOCK", "static_source_empty"
                    else:
                        status, reason = "PASS", "static_or_snapshot_source"
                elif is_event:
                    receipt = event_receipt(dataset_id)
                    receipt_date = str(receipt.get("trade_date", ""))[:10] if receipt else None
                    receipt_status = str(receipt.get("status", "")) if receipt else ""
                    if receipt_date != date or receipt_status not in {"PASS", "WARN"}:
                        status, reason = event_missing_status, "event_source_unconfirmed_or_stale"
                    elif (dataset_id == "index_rebalance_announcements_pit"
                          and receipt is not None
                          and receipt.get("row_count") == 0 and not frame.empty):
                        status, reason = "BLOCK", "event_rows_conflict_with_empty_receipt"
                    elif frame.empty:
                        status, reason = "PASS", "event_source_checked_no_rows"
                    else:
                        max_date = pd.to_datetime(frame["trade_date"], errors="coerce").max()
                        status = "PASS" if pd.notna(max_date) and max_date >= as_of else event_missing_status
                        reason = (
                            "event_source_current_receipt_and_rows"
                            if status == "PASS" else "event_source_receipt_but_rows_stale"
                        )
                elif dataset_id in _CROSS_TIMEZONE_PREOPEN_DATASETS:
                    if frame.empty or "trade_date" not in frame.columns:
                        status, reason = "BLOCK", "cross_timezone_preopen_empty"
                    else:
                        max_date = pd.to_datetime(frame["trade_date"], errors="coerce").max()
                        if pd.isna(max_date) or (as_of - max_date).days > 5:
                            status, reason = "BLOCK", "cross_timezone_preopen_stale"
                        else:
                            status, reason = "PASS", "cross_timezone_preopen_fresh"
                elif is_pit_asof:
                    date_column = _PIT_ASOF_DATASETS[dataset_id]
                    if frame.empty or date_column not in frame.columns:
                        available = frame
                    else:
                        publish_dates = pd.to_datetime(frame[date_column], errors="coerce")
                        available = frame.loc[publish_dates.le(as_of)].copy()
                        if date_column == "snapshot_date" and not available.empty:
                            latest = pd.to_datetime(available[date_column], errors="coerce").max()
                            available = available.loc[
                                pd.to_datetime(available[date_column], errors="coerce").eq(latest)
                            ]
                    available_codes = {
                        normalize_stock_code(code)
                        for code in available.get("stock_code", pd.Series(dtype=str)).dropna()
                        if normalize_stock_code(code)
                    }
                    if dataset_id == "universe_csi300_pit":
                        coverage = min(1.0, len(available_codes) / 300.0)
                    elif dataset_id == "universe_csi500_pit":
                        coverage = min(1.0, len(available_codes) / 500.0)
                    else:
                        required_codes = {
                            normalize_stock_code(code) for code in codes if normalize_stock_code(code)
                        }
                        # Counting rows alone can report 100% when the source
                        # contains a different 1,000-stock snapshot.  Coverage
                        # is the intersection with the exact runtime universe.
                        covered = len(required_codes & available_codes)
                        coverage = covered / len(required_codes) if required_codes else 0.0
                    fina_metrics = [c for c in ("roe_waa", "netprofit_yoy", "ocf_to_profit", "roe") if c in available.columns]
                    if not len(available):
                        status, reason = "BLOCK", "no_pit_rows_as_of_trade_date"
                    elif dataset_id == "universe_csi300_pit" and (
                        date_column not in available or (as_of - latest).days > 40
                    ):
                        status, reason = "BLOCK", "csi300_snapshot_missing_or_stale"
                    elif dataset_id == "fina_indicator" and fina_metrics and not available[fina_metrics].notna().any().any():
                        status, reason = "BLOCK", "fina_indicator_metrics_all_nan"
                    elif coverage < 0.90 if dataset_id == "universe_csi500_pit" else coverage < 0.95:
                        status, reason = "BLOCK", f"pit_coverage_below_threshold:{coverage:.3f}" if dataset_id == "universe_csi500_pit" else f"pit_coverage_below_95pct:{coverage:.3f}"
                    else:
                        status, reason = "PASS", f"pit_asof_coverage:{coverage:.3f}"
                        if refresh_health := _raw_refresh_health(provider, dataset_id, date):
                            status, reason = refresh_health
                elif frame.empty:
                    status, reason = "BLOCK", "no_rows_for_trade_date"
                else:
                    max_date = pd.to_datetime(frame["trade_date"], errors="coerce").max()
                    status = "PASS" if pd.notna(max_date) and max_date >= as_of else "BLOCK"
                    reason = "current_trade_date_present" if status == "PASS" else "source_stale"
                    if status == "PASS" and (refresh_health := _raw_refresh_health(provider, dataset_id, date)):
                        status, reason = refresh_health
                req_cols = item.get("required_columns") or []
                if status == "PASS" and req_cols:
                    col_check = validate_required_columns(frame, list(req_cols))
                    if col_check is not None:
                        status, reason = col_check
                if is_optional and status == "BLOCK":
                    status = "WARN"
                    reason = f"optional_source_unavailable:{reason}"
                rows.append({
                    "strategy_id": card.strategy_id, "dataset_id": dataset_id,
                    "logical_name": logical, "trade_date": date, "status": status,
                    "reason": reason, "row_count": int(len(frame)),
                })
            except ModuleNotFoundError:
                raise
            except Exception as exc:
                err_reason = f"read_error:{type(exc).__name__}"
                rows.append({
                    "strategy_id": card.strategy_id, "dataset_id": dataset_id,
                    "logical_name": logical, "trade_date": date,
                    "status": "WARN" if is_optional else "BLOCK",
                    "reason": f"optional_source_unavailable:{err_reason}" if is_optional else err_reason,
                    "row_count": 0,
                })
    if universe_error:
        rows.append({
            "strategy_id": "__universe__", "dataset_id": "universe_csi1000",
            "logical_name": "universe.csi1000", "trade_date": date,
            "status": "BLOCK", "reason": universe_error, "row_count": 0,
        })
    else:
        # Local providers record the exact source used by universe().  A
        # static fallback is useful for ad-hoc research, but it is not valid
        # evidence for a paper/release run and must be visible as a hard gate.
        try:
            snapshot_reads = provider.snapshot().get("reads", [])
        except (AttributeError, TypeError, ValueError):
            snapshot_reads = []
        universe_reads = [
            read for read in snapshot_reads
            if str(read.get("dataset_id", "")) == "universe_csi1000"
        ]
        issues = [str(issue) for read in universe_reads for issue in (read.get("issues") or [])]
        if any(issue.startswith("universe_snapshot_asof_approximate") for issue in issues):
            rows.append({
                "strategy_id": "__universe__", "dataset_id": "universe_csi1000",
                "logical_name": "universe.csi1000", "trade_date": date,
                "status": "BLOCK", "reason": "static_universe_is_not_pit_authoritative",
                "row_count": len(codes),
            })
    return pd.DataFrame(rows)




_SPARSE_FUNDAMENTAL_COLUMNS = frozenset({
    "dv_ttm",
    "dv_ratio",
    "pe_ttm",
    "pe",
    "ps_ttm",
    "ps",
    "ocf_to_profit",
    "netprofit_yoy",
    "dt_netprofit_yoy",
})


def validate_required_columns(
    frame: pd.DataFrame,
    required_columns: list[str] | tuple[str, ...],
    *,
    min_non_null_rate: float = 0.80,
    sparse_min_non_null_rate: float = 0.50,
    column_min_non_null: dict[str, float] | None = None,
    exempt_mask: dict[str, pd.Series] | None = None,
) -> tuple[str, str] | None:
    """Block silent column drops, excessive NaNs, or all-zero numeric fallbacks.

    Sparse fundamental columns (e.g. ``dv_ttm`` where ~30% of A-shares pay no dividend)
    use ``sparse_min_non_null_rate`` unless overridden via ``column_min_non_null``.
    """
    if not required_columns:
        return None
    if frame is None or frame.empty:
        return "BLOCK", f"required_column_empty_frame:{required_columns[0]}"
    overrides = column_min_non_null or {}
    exemptions = exempt_mask or {}
    for col in required_columns:
        if col not in frame.columns:
            return "BLOCK", f"required_column_missing:{col}"
        series = frame[col]
        if col in exemptions and exemptions[col] is not None:
            mask = exemptions[col].reindex(frame.index, fill_value=False).astype(bool)
            effective = series.loc[~mask]
            non_null_rate = float(effective.notna().mean()) if not effective.empty else 1.0
        else:
            non_null_rate = float(series.notna().mean())
        threshold = overrides.get(
            col,
            sparse_min_non_null_rate if col in _SPARSE_FUNDAMENTAL_COLUMNS else min_non_null_rate,
        )
        if non_null_rate < threshold:
            return "BLOCK", f"required_column_null_rate_high:{col}:{non_null_rate:.3f}"
        numeric = pd.to_numeric(series, errors="coerce").dropna()
        if not numeric.empty and bool((numeric == 0.0).all()):
            return "BLOCK", f"required_column_all_zero:{col}"
    return None


def scan_unadjusted_price_jumps(
    prices: pd.DataFrame,
    *,
    max_abs_jump: float = 0.25,
) -> pd.DataFrame:
    """Detect missing adj_factor or unexplained single-day jumps indicative of unadjusted feeds."""
    cols = ["stock_code", "trade_date", "jump_return", "issue"]
    if prices is None or prices.empty or not {"stock_code", "trade_date", "close"}.issubset(prices.columns):
        return pd.DataFrame(columns=cols)
    df = prices.copy()
    df["trade_date"] = pd.to_datetime(df["trade_date"], errors="coerce")
    df = df.dropna(subset=["trade_date"]).sort_values(["stock_code", "trade_date"])
    issues: list[dict[str, object]] = []
    if "adj_factor" in df.columns and df["adj_factor"].isna().all():
        issues.append(
            {
                "stock_code": "__all__",
                "trade_date": str(df["trade_date"].max().date()),
                "jump_return": float("nan"),
                "issue": "adj_factor_all_nan",
            }
        )
    for code, grp in df.groupby("stock_code", sort=False):
        code_str = str(code)
        # Skip STAR (688) and BSE (8/4/920) 20%-30% limit boards for the 25% heuristic
        bare_code = code_str.split(".")[-1] if "." in code_str and code_str.split(".")[0].isalpha() else code_str.split(".")[0]
        if bare_code.startswith(("688", "8", "4", "920")) or code_str.lower().startswith("bj."):
            continue
        close = pd.to_numeric(grp["close"], errors="coerce")
        if "adj_factor" in grp.columns and grp["adj_factor"].notna().any():
            adj = pd.to_numeric(grp["adj_factor"], errors="coerce").ffill()
            eff_px = close * adj
        else:
            eff_px = close
        eff_px = eff_px.where(eff_px.gt(0.0))
        ret = eff_px.pct_change(fill_method=None).replace([float("inf"), float("-inf")], float("nan"))
        flagged = grp.loc[ret.notna() & (ret.abs() > max_abs_jump)]
        for idx, row in flagged.iterrows():
            issues.append(
                {
                    "stock_code": code_str,
                    "trade_date": str(pd.Timestamp(row["trade_date"]).date()),
                    "jump_return": float(ret.loc[idx]),
                    "issue": "unadjusted_price_jump_detected",
                }
            )
    return pd.DataFrame(issues, columns=cols)




def validate_stock_daily_contract(
    frame: pd.DataFrame,
    *,
    required_fields: tuple[str, ...] = (
        "stock_code",
        "trade_date",
        "open",
        "high",
        "low",
        "close",
        "change_pct",
    ),
    min_non_null_rate: float = 0.99,
) -> dict[str, object]:
    """Validate ``stock_daily`` contract while exempting legitimate IPO/first-trade rows.

    Early NEEQ/BSE migration or IPO first-trading-day bars (e.g. ``920xxx.BJ``) legitimately
    have ``pre_close=NaN`` (or ``<= 0``), which makes ``change_pct=NaN``. Such rows are
    counted under ``exempted_first_trade_rows`` instead of triggering a false contract failure.
    Any ``change_pct`` null on a bar with valid ``pre_close > 0`` (or non-first bar) still fails.
    """
    if frame is None or frame.empty:
        return {
            "status": "BLOCK",
            "reason": "stock_daily_empty_frame",
            "exempted_first_trade_rows": 0,
            "invalid_change_pct_nulls": 0,
        }

    code_col = "stock_code" if "stock_code" in frame.columns else ("ts_code" if "ts_code" in frame.columns else None)
    date_col = "trade_date" if "trade_date" in frame.columns else None
    missing = [c for c in required_fields if c not in frame.columns and not (c == "stock_code" and code_col is not None)]
    if missing:
        return {
            "status": "BLOCK",
            "reason": f"required_field_missing:{missing[0]}",
            "exempted_first_trade_rows": 0,
            "invalid_change_pct_nulls": 0,
        }

    exempt_first = pd.Series(False, index=frame.index, dtype=bool)
    if "pre_close" in frame.columns:
        pre_close_num = pd.to_numeric(frame["pre_close"], errors="coerce")
        exempt_first = exempt_first | pre_close_num.isna() | (pre_close_num <= 0.0)
    elif code_col is not None and date_col is not None:
        ordered = frame.sort_values([code_col, date_col])
        first_idx = ordered.groupby(code_col, sort=False).head(1).index
        exempt_first.loc[first_idx] = True

    invalid_chg_nulls = 0
    exempted_count = 0
    if "change_pct" in frame.columns:
        chg_null = pd.to_numeric(frame["change_pct"], errors="coerce").isna()
        exempted_count = int((chg_null & exempt_first).sum())
        invalid_chg_nulls = int((chg_null & ~exempt_first).sum())
        if invalid_chg_nulls > 0:
            return {
                "status": "BLOCK",
                "reason": f"change_pct_null_with_valid_pre_close:{invalid_chg_nulls}",
                "exempted_first_trade_rows": exempted_count,
                "invalid_change_pct_nulls": invalid_chg_nulls,
            }

    check_cols = [code_col if c == "stock_code" and code_col else c for c in required_fields]
    exempt_map = {"change_pct": exempt_first} if "change_pct" in frame.columns else None
    err = validate_required_columns(
        frame,
        check_cols,
        min_non_null_rate=min_non_null_rate,
        exempt_mask=exempt_map,
    )
    if err is not None:
        return {
            "status": err[0],
            "reason": err[1],
            "exempted_first_trade_rows": exempted_count,
            "invalid_change_pct_nulls": invalid_chg_nulls,
        }
    return {
        "status": "PASS",
        "reason": "ok_with_first_trade_exemptions" if exempted_count > 0 else "ok",
        "exempted_first_trade_rows": exempted_count,
        "invalid_change_pct_nulls": 0,
    }


__all__ = [
    "scan_unadjusted_price_jumps",
    "source_health",
    "validate_required_columns",
    "validate_stock_daily_contract",
]
